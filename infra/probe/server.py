"""Internal, stateless Stratix regional probe."""
import argparse
import json
import math
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.protocol_version == "HTTP/1.1" and (
            self.headers.get_all("Transfer-Encoding")
            or self.headers.get_all("Content-Length", []) not in ([], ["0"])
        ):
            # This probe never consumes request bodies. Close rather than
            # interpreting an unread body as the next request.
            self.close_connection = True
            status, payload = 400, {"error": "request body unsupported"}
        elif self.path == "/healthz":
            status, payload = 200, {"status": "ok"}
        elif self.path == "/":
            status, payload = 200, {"region": self.server.region}
        else:
            status, payload = 404, {"error": "not found"}
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if self.protocol_version == "HTTP/1.1" and self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)


class PersistentHandler(Handler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        self.timeout = self.server.idle_timeout
        super().setup()


def make_server(region, address=("0.0.0.0", 8080), *, http11=False, idle_timeout=5.0):
    if not region:
        raise ValueError("STRATIX_REGION is required")
    if http11 and not (math.isfinite(idle_timeout) and 0 < idle_timeout <= 60):
        raise ValueError("HTTP/1.1 idle timeout must be finite and in (0, 60] seconds")
    server = ThreadingHTTPServer(address, PersistentHandler if http11 else Handler)
    server.idle_timeout = idle_timeout
    server.region = region
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--http11", action="store_true",
                        help="local persistent-session drill mode (loopback only)")
    parser.add_argument("--idle-timeout", type=float, default=5.0,
                        help="HTTP/1.1 socket inactivity timeout in seconds")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    host = "127.0.0.1" if args.http11 else "0.0.0.0"
    with make_server(os.environ["STRATIX_REGION"], (host, args.port),
                     http11=args.http11, idle_timeout=args.idle_timeout) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
