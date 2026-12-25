from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
from urllib.parse import urlsplit

from infra.probe.failover_sample import REGIONS, read_probe
from infra.probe.held_probe import HeldProbe, HeldSample, summarize_recovery
from infra.probe.server import make_server


SOURCE, TARGET = REGIONS


class RouteFixture(BaseHTTPRequestHandler):
    """HTTP/1.1 test server with routing fixed at connection setup."""

    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        with self.server.lock:
            self.server.accepts += 1
            self.identity = self.server.accepts
            self.region = self.server.region

    def log_message(self, *_):
        pass

    def do_GET(self):
        with self.server.lock:
            self.server.requests.append((self.identity, self.region))
            mode = self.server.modes.get(self.identity)
        if mode == "eof":
            # Close after receiving the request, without an HTTP response.
            self.close_connection = True
            return
        if mode == "timeout":
            self.server.release.wait(3)
            self.close_connection = True
            return
        body = json.dumps({"region": self.region}).encode()
        if mode == "oversize":
            body = b" " * 4097
        self.send_response(503 if mode == "unavailable" else 200)
        self.send_header("Content-Length", str(len(body)))
        if mode == "close":
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def running(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield urlsplit(f"http://127.0.0.1:{server.server_port}")
        finally:
            if hasattr(server, "release"):
                server.release.set()
            server.shutdown()
            thread.join()


def route_fixture():
    server = ThreadingHTTPServer(("127.0.0.1", 0), RouteFixture)
    server.lock = threading.Lock()
    server.region = SOURCE
    server.accepts = 0
    server.requests = []
    server.modes = {}
    server.release = threading.Event()
    return server


class TestHeldProbe(unittest.TestCase):
    def test_new_flow_switch_does_not_prove_old_flow_recovery(self):
        server = route_fixture()
        with running(server) as origin:
            with HeldProbe(origin, 1) as held:
                baseline = held.sample()
                self.assertEqual((baseline.outcome, baseline.region), ("ok", SOURCE))
                with server.lock:
                    server.region = TARGET
                fresh = read_probe(origin, 1)
                self.assertEqual((fresh.outcome, fresh.region), ("ok", TARGET))
                old = held.sample()
                self.assertEqual((old.outcome, old.region), ("ok", SOURCE))
                self.assertTrue(held.active)
                with server.lock:
                    self.assertEqual(server.requests, [(1, SOURCE), (2, TARGET), (1, SOURCE)])
                    server.modes[1] = "eof"
                disconnected = held.sample()
                self.assertEqual((disconnected.outcome, disconnected.end_reason), ("transport", "peer_eof"))
                self.assertFalse(held.active)
                with self.assertRaisesRegex(RuntimeError, "reconnect explicitly"):
                    held.sample()
                with server.lock:
                    self.assertEqual(server.accepts, 2)
            with HeldProbe(origin, 1) as reconnected:
                recovered = reconnected.sample()
                self.assertEqual((recovered.outcome, recovered.region), ("ok", TARGET))
            with server.lock:
                self.assertEqual(server.requests, [
                    (1, SOURCE), (2, TARGET), (1, SOURCE), (1, SOURCE), (3, TARGET),
                ])
            self.assertLessEqual(old.finished_ns, disconnected.started_ns)
            self.assertLessEqual(disconnected.finished_ns, recovered.started_ns)
            report = summarize_recovery([baseline, old, disconnected], [recovered], TARGET)
            self.assertEqual(report, {
                "last_old_socket_success_ns": old.finished_ns,
                "old_socket_end_observed_ns": disconnected.finished_ns,
                "old_socket_end_reason": "peer_eof",
                "disconnect_detected_ns": disconnected.finished_ns,
                "first_validated_target_response_ns": recovered.finished_ns,
            })
            self.assertIsNone(summarize_recovery([baseline], [], TARGET)
                              ["first_validated_target_response_ns"])

    def test_http_10_or_declared_close_is_not_a_persistent_flow(self):
        with running(make_server(SOURCE, ("127.0.0.1", 0))) as origin:
            with HeldProbe(origin, 1) as old:
                sample = old.sample()
                self.assertEqual((sample.outcome, sample.region), ("ok", SOURCE))
                self.assertEqual(sample.end_reason, "peer_declared_close")
                self.assertFalse(old.active)
                with self.assertRaises(RuntimeError):
                    old.sample()
        server = route_fixture()
        with running(server) as origin, HeldProbe(origin, 1) as held:
            self.assertEqual(held.sample().region, SOURCE)
            with server.lock:
                server.modes[1] = "close"
            self.assertEqual(held.sample().end_reason, "peer_declared_close")
            self.assertFalse(held.active)
            with self.assertRaises(RuntimeError):
                held.sample()
            with server.lock:
                self.assertEqual(server.accepts, 1)

    def test_timeout_is_not_tcp_eof_and_recovery_can_remain_unobserved(self):
        server = route_fixture()
        with running(server) as origin, HeldProbe(origin, 0.2) as held:
            before = held.sample()
            self.assertEqual(before.region, SOURCE)
            with server.lock:
                server.modes[1] = "timeout"
            sample = held.sample()
            self.assertEqual((sample.outcome, sample.end_reason), ("timeout", "timeout_discarded"))
            self.assertFalse(held.active)
            with self.assertRaises(RuntimeError):
                held.sample()
            server.release.set()
            # Bound recovery attempts: all explicit new connections still
            # reach the source, so no target response was observed.
            attempts = []
            for _ in range(3):
                with HeldProbe(origin, 1) as new:
                    recovery = new.sample()
                attempts.append(recovery)
            report = summarize_recovery([before, sample], attempts, TARGET)
            self.assertIsNone(report["first_validated_target_response_ns"])
            self.assertIsNone(report["disconnect_detected_ns"])
            self.assertEqual(report["old_socket_end_reason"], "timeout_discarded")
            with server.lock:
                self.assertEqual(server.accepts, 4)

    def test_http_error_does_not_imply_disconnect_but_oversize_discards(self):
        server = route_fixture()
        with running(server) as origin, HeldProbe(origin, 1) as held:
            self.assertEqual(held.sample().region, SOURCE)
            with server.lock:
                server.modes[1] = "unavailable"
            failed = held.sample()
            self.assertEqual((failed.outcome, failed.status, failed.end_reason),
                             ("http_error", 503, None))
            self.assertTrue(held.active)
            with server.lock:
                del server.modes[1]
            self.assertEqual(held.sample().region, SOURCE)
            with server.lock:
                server.modes[1] = "oversize"
            oversize = held.sample()
            self.assertEqual((oversize.outcome, oversize.end_reason),
                             ("invalid_body", "response_not_drained"))
            self.assertFalse(held.active)
            with self.assertRaises(RuntimeError):
                held.sample()
            with server.lock:
                self.assertEqual(server.accepts, 1)

    def test_summary_requires_end_and_keeps_timing_order(self):
        src = HeldSample(1, 2, "ok", SOURCE, 200, None)
        target = HeldSample(3, 4, "ok", TARGET, 200, None)
        end = HeldSample(5, 6, "transport", None, None, "peer_eof")
        self.assertIsNone(summarize_recovery([src], [target], TARGET)
                          ["first_validated_target_response_ns"])
        with self.assertRaisesRegex(ValueError, "observation order"):
            summarize_recovery([src, end], [target], TARGET)
        with self.assertRaisesRegex(ValueError, "cannot continue"):
            summarize_recovery([end, HeldSample(7, 8, "ok", SOURCE, 200, None)], [], TARGET)
