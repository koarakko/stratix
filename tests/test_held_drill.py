from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from infra.probe.held_drill import (
    _attempt, _collect_reconnects, add_fault_observation, main, run,
)
from infra.probe.held_probe import HeldSample
from infra.probe.server import make_server
from test_held_probe import RouteFixture, SOURCE, TARGET, route_fixture, running


class ScriptedRoute(RouteFixture):
    """Advance deterministically on requests, never on timing sleeps."""

    def do_GET(self):
        with self.server.lock:
            ordinal = sum(1 for ident, _ in self.server.requests if ident == self.identity)
            if self.identity == 1 and ordinal == 0:
                # Existing connection remains pinned to source.
                self.server.region = TARGET
            elif self.identity == 1 and ordinal == 2:
                self.server.modes[1] = "eof"
            elif self.identity == 4:
                self.server.modes[4] = "unavailable"
            elif self.identity == 2 and self.server.marker is not None:
                from time import monotonic_ns
                self.server.marker.write_text(str(monotonic_ns()))
        super().do_GET()


def scripted(marker=None):
    server = route_fixture()
    server.RequestHandlerClass = ScriptedRoute
    server.marker = marker
    return server


def args(origin, *extra):
    return [origin.geturl(), "--source", SOURCE, "--target", TARGET,
            "--held-count", "3", "--retry-count", "2", "--interval", "0",
            "--timeout", "1", "--recovery-window", "5", *extra]


class HeldDrillTests(unittest.TestCase):
    def test_cli_failed_reconnect_then_target_with_independent_fault_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "fault"
            server = scripted(marker)
            with running(server) as origin:
                result = subprocess.run(
                    [sys.executable, "-m", "infra.probe.held_drill", *args(
                        origin, "--fault-marker", str(marker))],
                    capture_output=True, text=True, timeout=10,
                )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertTrue(report["source_persistent_baseline_before_fault"])
            self.assertEqual(report["recovery_state"], "target_after_observed_disconnect")
            self.assertEqual(report["old_socket_end_reason"], "peer_eof")
            self.assertEqual(report["disconnect_detected_ns"], report["held_samples"][2]["finished_ns"])
            self.assertEqual([s["region"] for s in report["fresh_samples"]], [TARGET, TARGET])
            self.assertEqual([s["region"] for s in report["held_samples"]], [SOURCE, SOURCE, None])
            self.assertEqual([s["outcome"] for s in report["reconnect_samples"]], ["http_error", "ok"])
            self.assertEqual(report["first_validated_target_response_ns"],
                             report["reconnect_samples"][1]["finished_ns"])
            self.assertLess(report["first_fresh_target_response_ns"], report["last_old_socket_success_ns"])
            self.assertLess(report["last_old_socket_success_ns"], report["disconnect_detected_ns"])
            self.assertLess(report["disconnect_detected_ns"], report["first_validated_target_response_ns"])
            self.assertGreaterEqual(report["first_validated_target_response_seconds_from_fault"], 0)
            with server.lock:
                self.assertEqual(server.requests, [
                    (1, SOURCE), (2, TARGET), (1, SOURCE), (3, TARGET),
                    (1, SOURCE), (4, TARGET), (5, TARGET),
                ])

    def test_fresh_target_is_not_recovery_when_old_socket_stays_open(self):
        with running(scripted()) as origin:
            report = run(origin, SOURCE, TARGET, held_count=2, retry_count=2, interval=0)
        self.assertEqual(report["recovery_state"], "old_session_end_not_observed")
        self.assertIsNotNone(report["first_fresh_target_response_ns"])
        self.assertIsNone(report["old_socket_end_observed_ns"])
        self.assertIsNone(report["disconnect_detected_ns"])
        self.assertIsNone(report["first_validated_target_response_ns"])
        self.assertEqual(report["reconnect_samples"], [])

    def test_retry_budget_exhaustion_preserves_failed_attempt(self):
        with running(scripted()) as origin, redirect_stdout(StringIO()) as out:
            code = main(args(origin, "--retry-count", "1"))
        report = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(report["recovery_state"], "target_not_observed_in_window")
        self.assertEqual(len(report["reconnect_samples"]), 1)
        self.assertEqual(report["reconnect_samples"][0]["status"], 503)
        self.assertIsNone(report["first_validated_target_response_ns"])
        self.assertIsNotNone(report["disconnect_detected_ns"])

    def test_http_10_source_response_does_not_establish_baseline(self):
        with running(make_server(SOURCE, ("127.0.0.1", 0))) as origin, redirect_stdout(StringIO()) as out:
            code = main(args(origin))
        report = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(report["recovery_state"], "source_persistent_baseline_not_observed")
        self.assertEqual(report["held_samples"][0]["end_reason"], "peer_declared_close")
        self.assertEqual(report["reconnect_samples"], [])
        self.assertIsNone(report["disconnect_detected_ns"])

    def test_held_timeout_can_recover_without_observed_tcp_disconnect(self):
        server = route_fixture()
        class TimeoutRoute(RouteFixture):
            def do_GET(self):
                with self.server.lock:
                    if self.identity == 1:
                        if self.server.requests:
                            self.server.modes[1] = "timeout"
                        else:
                            self.server.region = TARGET
                super().do_GET()
        server.RequestHandlerClass = TimeoutRoute
        with running(server) as origin:
            report = run(origin, SOURCE, TARGET, held_count=2, retry_count=2,
                         timeout=0.2, interval=0, recovery_window=2)
        self.assertEqual(report["recovery_state"], "target_after_session_end_without_observed_disconnect")
        self.assertEqual(report["old_socket_end_reason"], "timeout_discarded")
        self.assertIsNone(report["disconnect_detected_ns"])
        self.assertIsNotNone(report["first_validated_target_response_ns"])

    def test_connection_establishment_failures_are_recorded(self):
        from urllib.parse import urlsplit
        origin = urlsplit("http://127.0.0.1:1")
        for error, outcome, reason in (
            (ConnectionRefusedError(), "transport", "connect_failed"),
            (TimeoutError(), "timeout", "connect_timeout"),
        ):
            with self.subTest(reason=reason), patch(
                "infra.probe.held_drill.HeldProbe.__enter__", side_effect=error
            ):
                result = _attempt(origin, 1)
                self.assertEqual((result.outcome, result.end_reason), (outcome, reason))
                report = run(origin, SOURCE, TARGET, held_count=2, retry_count=1, interval=0)
                self.assertFalse(report["source_persistent_baseline_observed"])
                self.assertEqual(report["held_samples"][0]["end_reason"], reason)
                self.assertEqual(report["reconnect_samples"], [])

    def test_deadline_prevents_another_connection_and_excludes_late_target(self):
        late = HeldSample(10, 21, "ok", TARGET, 200, None)
        with patch("infra.probe.held_drill.monotonic_ns", return_value=10), patch(
            "infra.probe.held_drill._attempt", return_value=late
        ) as attempt:
            samples = _collect_reconnects(None, TARGET, 20, 5, 1, 0)
        self.assertEqual(samples, [late])
        attempt.assert_called_once_with(None, 1e-8)
        with patch("infra.probe.held_drill.monotonic_ns", return_value=20), patch(
            "infra.probe.held_drill._attempt"
        ) as attempt:
            self.assertEqual(_collect_reconnects(None, TARGET, 20, 5, 1, 0), [])
        attempt.assert_not_called()
        # End-to-end summary rejects a late response even if HTTP 200.
        def late_reconnect(origin, target, deadline, *rest):
            return [HeldSample(deadline, deadline + 1, "ok", TARGET, 200, None)]
        with running(scripted()) as origin, patch(
            "infra.probe.held_drill._collect_reconnects", side_effect=late_reconnect
        ):
            report = run(origin, SOURCE, TARGET, held_count=3, retry_count=2, interval=0)
        self.assertEqual(report["recovery_state"], "target_not_observed_in_window")
        self.assertEqual(report["reconnect_samples"][0]["region"], TARGET)
        self.assertIsNone(report["first_validated_target_response_ns"])

    def test_late_fault_marker_cannot_turn_prior_session_end_into_post_fault_recovery(self):
        with running(scripted()) as origin:
            report = run(origin, SOURCE, TARGET, held_count=3, retry_count=2, interval=0)
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "fault"
            marker.write_text(str(report["old_socket_end_observed_ns"] + 1))
            add_fault_observation(report, marker)
        self.assertTrue(report["source_persistent_baseline_before_fault"])
        self.assertIsNotNone(report["first_validated_target_response_ns"])
        self.assertIsNone(report["first_validated_target_response_seconds_from_fault"])

    def test_declared_http_close_is_distinct_from_tcp_disconnect(self):
        server = route_fixture()
        class CloseRoute(RouteFixture):
            def do_GET(self):
                with self.server.lock:
                    if self.identity == 1:
                        if self.server.requests:
                            self.server.modes[1] = "close"
                        else:
                            self.server.region = TARGET
                super().do_GET()
        server.RequestHandlerClass = CloseRoute
        with running(server) as origin:
            report = run(origin, SOURCE, TARGET, held_count=2, retry_count=1, interval=0)
        self.assertEqual(report["recovery_state"], "target_after_session_end_without_observed_disconnect")
        self.assertEqual(report["old_socket_end_reason"], "peer_declared_close")
        self.assertIsNone(report["disconnect_detected_ns"])
        self.assertIsNotNone(report["first_validated_target_response_ns"])

    def test_invalid_limits_and_origin_fail_before_connection(self):
        from urllib.parse import urlsplit
        valid = urlsplit("http://127.0.0.1:1")
        for origin, overrides in (
            (urlsplit("http://user@127.0.0.1:1"), {}),
            (urlsplit("http://127.0.0.1:1/path"), {}),
            (valid, {"interval": float("nan")}),
            (valid, {"timeout": 0}),
            (valid, {"recovery_window": float("inf")}),
            (valid, {"retry_count": 0}),
            (valid, {"held_count": 1}),
        ):
            with self.subTest(origin=origin, overrides=overrides), patch(
                "infra.probe.held_drill.HeldProbe"
            ) as held:
                with self.assertRaises(ValueError):
                    run(origin, SOURCE, TARGET, **overrides)
                held.assert_not_called()
