"""Exercise the actual probe handler, not a replacement route fixture."""
from http.client import HTTPConnection
import json
import os
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

from infra.probe.held_probe import HeldProbe
from infra.probe.server import main, make_server
from test_held_probe import SOURCE, TARGET, running


class PersistentRegionalProbeTests(unittest.TestCase):
    def test_default_server_remains_http10(self):
        with running(make_server(SOURCE, ("127.0.0.1", 0))) as origin:
            conn = HTTPConnection(origin.hostname, origin.port, timeout=2)
            try:
                conn.request("GET", "/", headers={"Connection": "keep-alive"})
                with conn.getresponse() as response:
                    self.assertEqual(response.version, 10)
                    self.assertEqual(json.loads(response.read()), {"region": SOURCE})
                    self.assertTrue(response.will_close)
                self.assertIsNone(conn.sock)
            finally:
                conn.close()

    def test_real_handler_preserves_connection_and_frames_every_response(self):
        for region in (SOURCE, TARGET):
            with self.subTest(region=region), running(
                make_server(region, ("127.0.0.1", 0), http11=True)
            ) as origin:
                conn = HTTPConnection(origin.hostname, origin.port, timeout=2)
                try:
                    conn.connect()
                    original = conn.sock
                    conn.auto_open = 0
                    for path, status, payload in (
                        ("/", 200, {"region": region}),
                        ("/healthz", 200, {"status": "ok"}),
                        ("/missing", 404, {"error": "not found"}),
                        ("/", 200, {"region": region}),
                    ):
                        conn.request("GET", path)
                        with conn.getresponse() as response:
                            self.assertEqual(response.version, 11)
                            self.assertEqual(response.status, status)
                            self.assertFalse(response.will_close)
                            body = response.read()
                            self.assertEqual(int(response.getheader("Content-Length")), len(body))
                            self.assertEqual(json.loads(body), payload)
                        self.assertIs(conn.sock, original)
                    conn.request("GET", "/", headers={"Connection": "close"})
                    with conn.getresponse() as response:
                        self.assertEqual(response.getheader("Connection"), "close")
                        self.assertTrue(response.will_close)
                        self.assertEqual(json.loads(response.read()), {"region": region})
                    self.assertIsNone(conn.sock)
                finally:
                    conn.close()

    def test_idle_session_is_closed_by_real_handler(self):
        with running(make_server(SOURCE, ("127.0.0.1", 0), http11=True,
                                 idle_timeout=0.1)) as origin:
            # Receive a complete response, then wait for a real EOF. No
            # guessed elapsed time determines whether the peer has closed.
            with socket.create_connection((origin.hostname, origin.port), timeout=2) as sock:
                sock.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
                with sock.makefile("rb") as stream:
                    self.assertIn(b"200 OK", stream.readline())
                    headers = {}
                    while (line := stream.readline()) != b"\r\n":
                        self.assertTrue(line, "unexpected EOF in response headers")
                        key, value = line.split(b":", 1)
                        headers[key.lower()] = value.strip()
                    body = stream.read(int(headers[b"content-length"]))
                    self.assertEqual(json.loads(body), {"region": SOURCE})
                    self.assertEqual(stream.read(1), b"")
            # Another connection can serve traffic after the previous one ends.
            with HeldProbe(origin, 2) as held:
                self.assertEqual(held.sample().region, SOURCE)

    def test_body_framing_is_rejected_and_connection_closed(self):
        for headers, body in (
            ({"Content-Length": "3"}, b"abc"),
            ({"Transfer-Encoding": "chunked"}, b"0\r\n\r\n"),
        ):
            with self.subTest(headers=headers), running(
                make_server(SOURCE, ("127.0.0.1", 0), http11=True)
            ) as origin:
                conn = HTTPConnection(origin.hostname, origin.port, timeout=2)
                try:
                    conn.request("GET", "/", body=body, headers=headers)
                    with conn.getresponse() as response:
                        self.assertEqual(response.status, 400)
                        self.assertEqual(response.getheader("Connection"), "close")
                        self.assertTrue(response.will_close)
                        self.assertEqual(json.loads(response.read()), {"error": "request body unsupported"})
                    self.assertIsNone(conn.sock)
                finally:
                    conn.close()

    def test_invalid_idle_timeouts_rejected_before_listening(self):
        for value in (0, -1, float("nan"), float("inf"), 61):
            with self.subTest(value=value), self.assertRaises(ValueError):
                make_server(SOURCE, ("127.0.0.1", 0), http11=True, idle_timeout=value)

    def test_entry_point_http11_requires_explicit_opt_in_and_binds_loopback(self):
        with patch.dict(os.environ, STRATIX_REGION=SOURCE), patch(
            "infra.probe.server.make_server"
        ) as factory:
            main([])
            factory.assert_called_once_with(SOURCE, ("0.0.0.0", 8080),
                                            http11=False, idle_timeout=5.0)
            factory.reset_mock()
            main(["--http11", "--port", "8081", "--idle-timeout", "2"])
            factory.assert_called_once_with(SOURCE, ("127.0.0.1", 8081),
                                            http11=True, idle_timeout=2.0)

    def test_actual_runner_observes_healthy_persistent_baseline_without_claiming_recovery(self):
        with running(make_server(SOURCE, ("127.0.0.1", 0), http11=True)) as origin:
            result = subprocess.run(
                [sys.executable, "-m", "infra.probe.held_drill", origin.geturl(),
                 "--source", SOURCE, "--target", TARGET, "--held-count", "3",
                 "--retry-count", "2", "--interval", "0", "--timeout", "2",
                 "--recovery-window", "5"],
                capture_output=True, text=True, timeout=10,
            )
        report = json.loads(result.stdout)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(report["source_persistent_baseline_observed"])
        self.assertEqual(report["recovery_state"], "old_session_end_not_observed")
        self.assertEqual([s["region"] for s in report["held_samples"]], [SOURCE] * 3)
        self.assertEqual([s["region"] for s in report["fresh_samples"]], [SOURCE] * 2)
        self.assertEqual(report["reconnect_samples"], [])
        self.assertIsNone(report["old_socket_end_observed_ns"])
        self.assertIsNone(report["first_validated_target_response_ns"])
