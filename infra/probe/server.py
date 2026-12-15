"""Internal, stateless Stratix regional probe."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            status, payload = 200, {"status": "ok"}
        elif self.path == "/":
            status, payload = 200, {"region": self.server.region}
        else:
            status, payload = 404, {"error": "not found"}
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def make_server(region, address=("0.0.0.0", 8080)):
    if not region:
        raise ValueError("STRATIX_REGION is required")
    server = ThreadingHTTPServer(address, Handler)
    server.region = region
    return server


if __name__ == "__main__":
    with make_server(os.environ["STRATIX_REGION"]) as server:
        server.serve_forever()
