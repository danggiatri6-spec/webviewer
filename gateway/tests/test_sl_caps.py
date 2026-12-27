"""Tests for SL CAPS seed capability client."""
from __future__ import annotations

import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway import llsd
from gateway.sl_caps import (
    DEFAULT_CAPABILITIES, SlCapsError, public_caps_summary, request_seed_capabilities,
)


class MockCapsHandler(BaseHTTPRequestHandler):
    mode = "ok"
    seen: list[dict] = []

    def log_message(self, fmt, *args):
        pass

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        try:
            req = llsd.loads(raw)
        except Exception:
            req = None
        MockCapsHandler.seen.append({"ctype": self.headers.get("Content-Type"), "req": req,
                                     "path": self.path})
        if MockCapsHandler.mode == "http500":
            self.send_response(500); self.end_headers(); return
        if MockCapsHandler.mode == "bad":
            body = b"<llsd><not-llsd"
        else:
            body = llsd.dumps({
                "EventQueueGet": "https://simhost.example:12043/cap/secret-event-token",
                "GetTexture": "https://simhost.example:12043/cap/secret-texture-token",
                "AgentState": "https://simhost.example:12043/cap/secret-state-token",
            })
        self.send_response(200)
        self.send_header("Content-Type", "application/llsd+xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class CapsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), MockCapsHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close()

    def setUp(self):
        MockCapsHandler.mode = "ok"
        MockCapsHandler.seen.clear()

    def test_seed_post_and_parse(self):
        url = f"http://127.0.0.1:{self.port}/cap/seed-secret-token"
        caps = request_seed_capabilities(url, ["EventQueueGet", "GetTexture"])
        self.assertEqual(caps["EventQueueGet"],
                         "https://simhost.example:12043/cap/secret-event-token")
        self.assertEqual(len(MockCapsHandler.seen), 1)
        req = MockCapsHandler.seen[0]
        self.assertEqual(req["ctype"], "application/llsd+xml")
        self.assertEqual(req["req"], ["EventQueueGet", "GetTexture"])

    def test_default_names_include_core_caps(self):
        url = f"http://127.0.0.1:{self.port}/cap/seed-secret-token"
        request_seed_capabilities(url)
        req = MockCapsHandler.seen[0]["req"]
        for name in ("EventQueueGet", "GetTexture", "GetMesh", "SimulatorFeatures"):
            self.assertIn(name, req)
        self.assertIn("EventQueueGet", DEFAULT_CAPABILITIES)

    def test_public_summary_hides_tokens(self):
        caps = {"EventQueueGet": "https://simhost.example:12043/cap/secret-event-token"}
        summary = public_caps_summary(caps)
        self.assertEqual(summary["names"], ["EventQueueGet"])
        self.assertEqual(summary["hosts"]["EventQueueGet"], "simhost.example")
        self.assertNotIn("secret-event-token", str(summary))

    def test_errors(self):
        MockCapsHandler.mode = "http500"
        with self.assertRaisesRegex(SlCapsError, "CAPS HTTP 500"):
            request_seed_capabilities(f"http://127.0.0.1:{self.port}/cap/x")
        MockCapsHandler.mode = "bad"
        with self.assertRaisesRegex(SlCapsError, "invalid LLSD"):
            request_seed_capabilities(f"http://127.0.0.1:{self.port}/cap/x")
        with self.assertRaises(SlCapsError):
            request_seed_capabilities("http://example.com/seed")  # non-loopback http rejected
        with self.assertRaises(SlCapsError):
            request_seed_capabilities("")


if __name__ == "__main__":
    unittest.main(verbosity=2)
