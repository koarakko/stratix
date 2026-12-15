import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from infra.probe.server import make_server


class TestRegionalProbe(unittest.TestCase):
    def test_health_region_and_unknown_path(self):
        for region in ("ap-northeast-1", "ap-northeast-3"):
            with self.subTest(region=region):
                with make_server(region, ("127.0.0.1", 0)) as server:
                    thread = threading.Thread(target=server.serve_forever)
                    thread.start()
                    try:
                        origin = f"http://127.0.0.1:{server.server_port}"
                        for path, expected in (
                            ("/", {"region": region}),
                            ("/healthz", {"status": "ok"}),
                        ):
                            with urlopen(origin + path, timeout=2) as response:
                                self.assertEqual(response.status, 200)
                                self.assertEqual(json.load(response), expected)
                        with self.assertRaises(HTTPError) as caught:
                            urlopen(origin + "/missing", timeout=2)
                        caught.exception.close()
                        self.assertEqual(caught.exception.code, 404)
                    finally:
                        server.shutdown()
                        thread.join(timeout=2)

    def test_missing_region(self):
        with self.assertRaises(ValueError):
            make_server("")
