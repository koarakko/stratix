"""Local integration of a reachable ingress, a fencing gate, and a journal."""
from contextlib import ExitStack
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import unittest

from infra.probe.server import PersistentHandler, make_server
from services.exchange.command_log import CommandJournal, JournalError
from services.exchange.fencing import FencingError, FencingGate, LeadershipToken
from test_held_probe import SOURCE, TARGET, running
from test_real_regional_cutover import Relay


class WriteFixture(PersistentHandler):
    """Test-only write endpoint; the token is bound to the backend, not the request."""

    def do_POST(self):
        # Only the local test client sends this fixed request format.
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server = self.server
        sequence, payload = message["sequence"], message["payload"]

        def append():
            server.calls.append((server.region, sequence, payload))
            return server.journal.append(sequence, payload)

        try:
            added = server.gate.run_authorized(server.token, append)
            status, result = (201 if added else 200), {"appended": added}
        except FencingError:
            status, result = 503, {"error": "write not authorized"}
        except JournalError:
            status, result = 409, {"error": "journal rejected command"}
        body = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class RegionalWriteFencingTests(unittest.TestCase):
    def run_direction(self, source, target):
        first = {"command": "place", "order_id": "fixture-1"}
        next_command = {"command": "cancel", "order_id": "fixture-1"}
        denied = {"command": "place", "order_id": "must-not-append"}
        tokens = {source: LeadershipToken(1, source), target: LeadershipToken(2, target)}
        gate = FencingGate(0)
        gate.install(tokens[source])
        calls = []
        with ExitStack() as stack:
            path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "commands"
            journal = CommandJournal(path)
            backends = {}
            for region in (source, target):
                server = make_server(region, ("127.0.0.1", 0),
                                     http11=True, idle_timeout=30)
                server.RequestHandlerClass = WriteFixture
                server.journal, server.gate = journal, gate
                server.token, server.calls = tokens[region], calls
                endpoint = stack.enter_context(running(server))
                backends[region] = (endpoint.hostname, endpoint.port)
            relay = Relay(backends, source)
            origin = stack.enter_context(running(relay))

            def connect():
                conn = HTTPConnection(origin.hostname, origin.port, timeout=2)
                stack.callback(conn.close)
                conn.connect()
                conn.auto_open = 0  # no implicit reconnection of a held socket
                return conn

            def request(conn, method, path, obj=None):
                sock = conn.sock
                self.assertIsNotNone(sock)
                body = json.dumps(obj).encode() if obj is not None else None
                conn.request(method, path, body=body)
                with conn.getresponse() as response:
                    self.assertFalse(response.will_close)
                    answer = response.status, json.loads(response.read())
                self.assertIs(conn.sock, sock)
                return answer

            def read(conn, region):
                self.assertEqual(request(conn, "GET", "/"), (200, {"region": region}))
                self.assertEqual(request(conn, "GET", "/healthz"), (200, {"status": "ok"}))

            def write(conn, seq, payload):
                return request(conn, "POST", "/commands", {"sequence": seq, "payload": payload})

            old = connect()
            read(old, source)
            self.assertEqual(write(old, 1, first), (201, {"appended": True}))
            baseline = path.read_bytes()
            self.assertEqual(calls, [(source, 1, first)])

            # No leader: still route traffic to a reachable backend. Neither
            # a live held flow nor a new flow can bypass the write fence.
            gate.revoke()
            relay.cutover(target)
            fresh = connect()
            for conn, region in ((old, source), (fresh, target)):
                read(conn, region)
                self.assertEqual(write(conn, 2, denied), (503, {"error": "write not authorized"}))
                self.assertEqual(path.read_bytes(), baseline)
                self.assertEqual(calls, [(source, 1, first)])

            gate.install(tokens[target])
            read(old, source)
            self.assertEqual(write(old, 2, denied), (503, {"error": "write not authorized"}))
            self.assertEqual(path.read_bytes(), baseline)
            self.assertEqual(calls, [(source, 1, first)])

            # New client resends its ambiguous first command to the new leader;
            # only the identical sequence/payload is idempotent.
            new = connect()
            read(new, target)
            self.assertEqual(write(new, 1, first), (200, {"appended": False}))
            self.assertEqual(path.read_bytes(), baseline)
            self.assertEqual(write(new, 1, denied), (409, {"error": "journal rejected command"}))
            self.assertEqual(path.read_bytes(), baseline)
            self.assertEqual(write(new, 2, next_command), (201, {"appended": True}))
            after = path.read_bytes()
            self.assertNotEqual(after, baseline)
            self.assertEqual(write(old, 3, denied), (503, {"error": "write not authorized"}))
            self.assertEqual(path.read_bytes(), after)
            self.assertEqual(calls, [
                (source, 1, first),
                (target, 1, first),
                (target, 1, denied),
                (target, 2, next_command),
            ])
            self.assertEqual(CommandJournal(path).entries(), (
                {"sequence": 1, "payload": first},
                {"sequence": 2, "payload": next_command},
            ))
            with relay.lock:
                self.assertEqual(relay.accepted, [source, target, target])
        self.assertEqual(relay.errors, [])

    def test_tokyo_to_osaka_write_fencing(self):
        self.run_direction(SOURCE, TARGET)

    def test_osaka_to_tokyo_write_fencing(self):
        self.run_direction(TARGET, SOURCE)
