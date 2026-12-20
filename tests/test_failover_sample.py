from contextlib import contextmanager, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from infra.probe.failover_sample import REGIONS, Sample, main, read_probe, summarize
from infra.probe.server import make_server


@contextmanager
def running(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield urlsplit(f"http://127.0.0.1:{server.server_port}")
        finally:
            server.shutdown()
            thread.join()


class TestFailoverSample(unittest.TestCase):
    def test_both_real_probe_regions(self):
        for region in REGIONS:
            with running(make_server(region, ("127.0.0.1", 0))) as origin:
                a, b = (read_probe(origin, 1) for _ in range(2))
            self.assertEqual((a.outcome, a.region, a.status), ("ok", region, 200))
            self.assertEqual(b.region, region)
            self.assertGreaterEqual(b.started_ns, a.finished_ns)

    def test_bad_http_and_invalid_bodies(self):
        class Stub(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(self.server.status)
                self.send_header("Content-Length", str(len(self.server.body) + self.server.extra))
                self.end_headers()
                self.wfile.write(self.server.body)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        with running(server) as origin:
            for status, body, extra, outcome in (
                (503, b"unavailable", 0, "http_error"),
                (200, b"{", 0, "invalid_body"),
                (200, b'{"region":"elsewhere"}', 0, "invalid_body"),
                (200, b'{"region":"ap-northeast-1"}', 20, "invalid_body"),
                (200, b" " * 4097, 0, "invalid_body"),
            ):
                with self.subTest(status=status, body=body[:32], extra=extra):
                    server.status, server.body, server.extra = status, body, extra
                    result = read_probe(origin, 1)
                    self.assertEqual((result.outcome, result.status), (outcome, status))
                    self.assertIsNone(result.region)

    def test_fault_streak_resets_on_error_or_source_response(self):
        src, dst = REGIONS
        seq = [src, dst, None, dst, src, dst, dst, dst]
        samples = [
            Sample(i * 10**9, i * 10**9 + 250_000_000, "ok" if region else "timeout", region)
            for i, region in enumerate(seq)
        ]
        result = summarize(samples, src, dst, 1_100_000_000, 3)
        self.assertTrue(result["source_baseline_observed"])
        self.assertEqual(result["overall"]["error_fraction"], 1 / 8)
        self.assertEqual(result["post_fault"]["error_fraction"], 1 / 6)
        self.assertEqual(result["target_streak_first_response_seconds"], 4.15)
        self.assertEqual(result["target_streak_confirmed_seconds"], 6.15)
        self.assertIsNone(summarize(samples[:-1], src, dst, 1_100_000_000, 3)
                          ["target_streak_confirmed_seconds"])
        self.assertFalse(summarize(samples, src, dst, 200_000_000, 3)
                         ["source_baseline_observed"])

    def test_cli_does_not_claim_switch_with_stale_marker(self):
        with tempfile.TemporaryDirectory() as temp, running(
            make_server(REGIONS[0], ("127.0.0.1", 0))
        ) as origin, redirect_stdout(StringIO()) as out:
            marker = Path(temp) / "observed"
            marker.write_text("0")
            code = main([origin.geturl(), "--source", REGIONS[0], "--target", REGIONS[1],
                         "--count", "1", "--fault-marker", str(marker)])
        report = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(report["overall"]["requests"], 1)
        self.assertIsNotNone(report["fault_marker_error"])
        self.assertIsNone(report["target_streak_confirmed_seconds"])

    def test_cli_with_observed_local_switch(self):
        from infra.probe.server import Handler

        class SwitchedProbe(Handler):
            def do_GET(self):
                self.server.requests += 1
                if self.server.requests == 2:
                    self.server.marker.write_text(str(time.monotonic_ns()))
                    self.server.region = REGIONS[1]
                super().do_GET()

        with tempfile.TemporaryDirectory() as temp, redirect_stdout(StringIO()) as out:
            marker = Path(temp) / "observed"
            server = ThreadingHTTPServer(("127.0.0.1", 0), SwitchedProbe)
            server.marker, server.region, server.requests = marker, REGIONS[0], 0
            with running(server) as origin:
                code = main([origin.geturl(), "--source", REGIONS[0], "--target", REGIONS[1],
                             "--count", "5", "--interval", "0.01", "--fault-marker", str(marker)])
        report = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(report["overall"]["regions"], dict(zip(REGIONS, (1, 4))))
        self.assertEqual(report["post_fault"]["requests"], 3)
        self.assertLess(report["target_streak_first_response_seconds"],
                        report["target_streak_confirmed_seconds"])

    def test_cli_checks_the_entire_post_confirmation_window(self):
        from infra.probe.server import Handler

        src, dst = REGIONS

        class ScriptedProbe(Handler):
            def do_GET(self):
                self.server.requests += 1
                if self.server.requests == 2:
                    self.server.marker.write_text(str(time.monotonic_ns()))
                self.server.region = next(self.server.regions)
                super().do_GET()

        for post, status, final_streak, regressions, error_count in (
            ([dst, dst, dst], 0, 3, 0, 0),
            ([dst, dst, dst, src], 1, 0, 1, 0),
            ([dst, dst, dst, None], 1, 0, 1, 1),
            ([dst, dst, dst, None, dst, dst, dst], 1, 3, 1, 1),
            ([None, dst, dst, dst], 0, 3, 0, 1),
        ):
            with self.subTest(post=post), tempfile.TemporaryDirectory() as temp:
                marker = Path(temp) / "observed"
                reads = iter([src, dst, *post])
                server = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedProbe)
                server.marker, server.requests = marker, 0
                server.regions = iter(region for region in [src, dst, *post] if region)

                def scripted_read(origin, timeout):
                    if next(reads) is None:
                        now = time.monotonic_ns()
                        return Sample(now, now, "timeout")
                    return read_probe(origin, timeout)

                with running(server) as origin, redirect_stdout(StringIO()) as out, patch(
                    "infra.probe.failover_sample.read_probe", side_effect=scripted_read
                ):
                    code = main([origin.geturl(), "--source", src, "--target", dst,
                                 "--count", str(2 + len(post)), "--interval", "0",
                                 "--fault-marker", str(marker)])
                report = json.loads(out.getvalue())
                self.assertEqual(code, status)
                self.assertEqual(report["target_final_streak"], final_streak)
                self.assertEqual(report["post_confirmation_non_target_samples"], regressions)
                self.assertEqual(report["post_fault"]["errors"], error_count)
                first_index = 3 if post[0] is None else 2
                samples = report["samples"]
                fault = report["fault_ns"]
                self.assertEqual(report["target_streak_first_response_seconds"],
                                 (samples[first_index]["finished_ns"] - fault) / 1e9)
                self.assertEqual(report["target_streak_confirmed_seconds"],
                                 (samples[first_index + 2]["finished_ns"] - fault) / 1e9)

    def test_observation_only_does_not_claim_drill_results(self):
        with running(make_server(REGIONS[0], ("127.0.0.1", 0))) as origin, redirect_stdout(StringIO()) as out:
            code = main([origin.geturl(), "--source", REGIONS[0], "--target", REGIONS[1],
                         "--count", "1"])
        self.assertEqual(code, 0)
        report = json.loads(out.getvalue())
        self.assertIsNone(report["post_fault"])
        self.assertIsNone(report["target_streak_confirmed_seconds"])
        self.assertEqual(report["target_final_streak"], 0)
        self.assertEqual(report["post_confirmation_non_target_samples"], 0)
