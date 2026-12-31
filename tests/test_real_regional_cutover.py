"""Local bidirectional cutover through a TCP relay and the real probe handlers."""
from contextlib import ExitStack
import select
import socket
from socketserver import BaseRequestHandler, ThreadingTCPServer
import threading
import unittest

from infra.probe.failover_sample import read_probe
from infra.probe.held_probe import HeldProbe, summarize_recovery
from infra.probe.server import make_server
from test_held_probe import SOURCE, TARGET, running


class RelayHandler(BaseRequestHandler):
    """Pin the backend once per TCP connection; never synthesize HTTP."""

    def handle(self):
        relay = self.server
        with relay.lock:
            region = relay.region
            relay.accepted.append(region)
            peer = self.request
            relay.active[peer] = region
            if len(relay.accepted) == 1:
                relay.first_peer = peer
        try:
            with socket.create_connection(relay.backends[region], timeout=2) as backend:
                peer.settimeout(2)
                while True:
                    readable, _, _ = select.select([peer, backend], [], [], 2)
                    if not readable:
                        continue
                    for sock in readable:
                        data = sock.recv(65536)
                        if not data:
                            return
                        other = backend if sock is peer else peer
                        other.sendall(data)
        except OSError as exc:
            with relay.lock:
                if peer not in relay.closed:
                    relay.errors.append(exc)
        finally:
            with relay.lock:
                relay.active.pop(peer, None)
                relay.closed.discard(peer)


class Relay(ThreadingTCPServer):
    # Close the listener only after the handlers have exited.
    daemon_threads = False

    def __init__(self, backends, source):
        super().__init__(("127.0.0.1", 0), RelayHandler)
        self.server_port = self.server_address[1]
        self.backends = backends
        self.region = source
        self.lock = threading.Lock()
        self.accepted = []
        self.active = {}
        self.first_peer = None
        self.closed = set()
        self.errors = []

    def cutover(self, target):
        with self.lock:
            self.region = target

    def disconnect_held(self, region):
        with self.lock:
            peer = self.first_peer
            if peer not in self.active or self.active[peer] != region:
                raise AssertionError("the original source flow is no longer active")
            self.closed.add(peer)
            # Send an actual TCP shutdown to the held client, not an
            # HTTP close header or a timeout.
            peer.shutdown(socket.SHUT_RDWR)


class RealRegionalCutoverTests(unittest.TestCase):
    def trace(self, source, target, *, switch, disconnect):
        with ExitStack() as stack:
            backends = {}
            for region in (source, target):
                origin = stack.enter_context(running(make_server(
                    region, ("127.0.0.1", 0), http11=True, idle_timeout=30
                )))
                backends[region] = (origin.hostname, origin.port)
            relay = Relay(backends, source)
            origin = stack.enter_context(running(relay))
            with HeldProbe(origin, 2) as held:
                baseline = held.sample()
                self.assertEqual((baseline.outcome, baseline.region), ("ok", source))
                self.assertTrue(held.active)
                if switch:
                    relay.cutover(target)
                fresh = read_probe(origin, 2)
                self.assertEqual((fresh.outcome, fresh.region),
                                 ("ok", target if switch else source))
                old = held.sample()
                self.assertEqual((old.outcome, old.region), ("ok", source))
                self.assertTrue(held.active)
                held_samples = [baseline, old]
                with relay.lock:
                    self.assertEqual(relay.accepted, [source, target if switch else source])
                if disconnect:
                    relay.disconnect_held(source)
                    ended = held.sample()
                    self.assertEqual(ended.outcome, "transport")
                    self.assertIn(ended.end_reason, ("peer_eof", "connection_reset"))
                    self.assertFalse(held.active)
                    with self.assertRaisesRegex(RuntimeError, "reconnect explicitly"):
                        held.sample()
                    held_samples.append(ended)
                else:
                    again = held.sample()
                    self.assertEqual((again.outcome, again.region), ("ok", source))
                    self.assertTrue(held.active)
                    held_samples.append(again)
                with HeldProbe(origin, 2) as new:
                    recovered = new.sample()
                    self.assertEqual((recovered.outcome, recovered.region),
                                     ("ok", target if switch else source))
                report = summarize_recovery(held_samples, [recovered], target)
                self.assertLessEqual(baseline.finished_ns, fresh.started_ns)
                self.assertLessEqual(fresh.finished_ns, old.started_ns)
                self.assertLessEqual(held_samples[-1].finished_ns, recovered.started_ns)
                if disconnect:
                    self.assertEqual(report["last_old_socket_success_ns"], old.finished_ns)
                    self.assertEqual(report["disconnect_detected_ns"], ended.finished_ns)
                    self.assertEqual(report["old_socket_end_observed_ns"], ended.finished_ns)
                    self.assertEqual(report["first_validated_target_response_ns"],
                                     recovered.finished_ns if switch else None)
                else:
                    self.assertIsNone(report["old_socket_end_observed_ns"])
                    self.assertIsNone(report["disconnect_detected_ns"])
                    self.assertIsNone(report["first_validated_target_response_ns"])
                with relay.lock:
                    self.assertEqual(relay.accepted, [source] + [target if switch else source] * 2)
        self.assertEqual(relay.errors, [])
        return fresh, report

    def test_real_tcp_cutover_and_disconnect_in_both_directions(self):
        for source, target in ((SOURCE, TARGET), (TARGET, SOURCE)):
            with self.subTest(source=source, target=target):
                fresh, report = self.trace(source, target, switch=True, disconnect=True)
                self.assertEqual(fresh.region, target)
                self.assertLessEqual(fresh.finished_ns, report["last_old_socket_success_ns"])
                self.assertLessEqual(report["last_old_socket_success_ns"],
                                     report["disconnect_detected_ns"])
                self.assertLessEqual(report["disconnect_detected_ns"],
                                     report["first_validated_target_response_ns"])

    def test_disconnect_without_cutover_does_not_produce_target_recovery(self):
        fresh, report = self.trace(SOURCE, TARGET, switch=False, disconnect=True)
        self.assertEqual(fresh.region, SOURCE)
        self.assertIsNotNone(report["disconnect_detected_ns"])
        self.assertIsNone(report["first_validated_target_response_ns"])

    def test_new_flow_cutover_without_disconnect_does_not_prove_recovery(self):
        fresh, report = self.trace(SOURCE, TARGET, switch=True, disconnect=False)
        self.assertEqual(fresh.region, TARGET)
        self.assertIsNone(report["disconnect_detected_ns"])
        self.assertIsNone(report["first_validated_target_response_ns"])
