"""Tests for /sl/enter, live region status and logout with a fake UDP circuit."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.sl_login_gateway import make_server
from gateway.tests.test_sl_login import MockLoginHandler, PASSWORD, USERNAME, ok_response


class FakeRegionClient:
    instances: list["FakeRegionClient"] = []
    fail = False

    def __init__(self, record, timeout=0.5, on_event=None):
        self.record = record
        self.region_x = record.get("region_x")
        self.region_y = record.get("region_y")
        self.on_event = on_event
        self.state = SimpleNamespace(
            connected=False, circuit_acked=False, handshake_received=False,
            handshake_replied=False, movement_complete=False, region_name="",
            region_id="", region_handle=0, position=(0.0, 0.0, 0.0),
            look_at=(1.0, 0.0, 0.0), channel_version="", sim_port=record.get("sim_port"),
            packets_in=0, packets_out=0, last_ping=None,
        )
        self.updates = 0
        self.logout_calls = 0
        self._chat_sent = False
        FakeRegionClient.instances.append(self)

    def start_handshake(self):
        if self.fail:
            return
        self.state.circuit_acked = True
        self.state.packets_out += 1

    def poll_once(self, timeout=0.1):
        if self.fail:
            return False
        if not self.state.connected:
            self.state.handshake_received = True
            self.state.handshake_replied = True
            self.state.movement_complete = True
            self.state.connected = True
            self.state.region_name = "FakeRegion"
            self.state.region_id = "region-id-1"
            self.state.region_handle = 123456789
            self.state.position = (128.5, 64.25, 25.0)
            self.state.look_at = (1.0, 0.0, 0.0)
            self.state.channel_version = "FakeSim 1.0"
            self.state.packets_in += 2
            self.on_event("region_handshake", {"sim_name": "FakeRegion"})
            self.on_event("agent_movement_complete", {"position": (128.5, 64.25, 25.0)})
            return True
        time.sleep(0.02)
        if not self._chat_sent:
            self._chat_sent = True
            self.state.packets_in += 1
            self.on_event("chat", {"from_name": "Alice", "source_id": "x", "owner_id": "x",
                                   "source_type": 1, "chat_type": 1, "audible": 1,
                                   "position": (1.0, 2.0, 3.0), "message": "hi from region"})
        return False

    def send_agent_update(self):
        self.updates += 1

    def logout(self, wait=1.0):
        self.logout_calls += 1
        self.state.connected = False
        self.on_event("logout_reply", {})


def fake_caps(seed_url, names, timeout=15.0):
    assert "seed-secret-value" in seed_url
    return {
        "EventQueueGet": "https://simhost.example:12043/cap/cap-secret-token-1",
        "GetTexture": "https://simhost.example:12043/cap/cap-secret-token-2",
        "GetMesh": "https://simhost.example:12043/cap/cap-secret-token-3",
    }


class RegionGatewayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        cls.mock = ThreadingHTTPServer(("127.0.0.1", 0), MockLoginHandler)
        cls.mock_port = cls.mock.server_address[1]
        MockLoginHandler.base_url = f"http://127.0.0.1:{cls.mock_port}"
        cls.mock_thread = threading.Thread(target=cls.mock.serve_forever, daemon=True)
        cls.mock_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.mock.shutdown(); cls.mock.server_close()

    def setUp(self):
        FakeRegionClient.instances.clear()
        FakeRegionClient.fail = False
        MockLoginHandler.script = [("/login.cgi", ok_response())]
        MockLoginHandler.requests = []
        self.gw = make_server("127.0.0.1", 0,
                              login_url=f"http://127.0.0.1:{self.mock_port}/login.cgi",
                              region_client_factory=FakeRegionClient,
                              caps_fetcher=fake_caps, region_connect_timeout=1.0,
                              caps_timeout=2.0)
        self.base = f"http://127.0.0.1:{self.gw.server_address[1]}"
        self.thread = threading.Thread(target=self.gw.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.gw.shutdown(); self.gw.server_close()

    def request(self, method, path, body=None):
        import urllib.error, urllib.request
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def login(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            code, body = self.request("POST", "/sl/login", {"username": USERNAME, "password": PASSWORD})
        self.assertEqual(code, 200)
        return body["webSession"], buf

    def test_enter_status_logout_flow_and_secret_redaction(self):
        token, buf = self.login()
        code, entered = self.request("POST", "/sl/enter", {"webSession": token})
        self.assertEqual(code, 200, entered)
        self.assertTrue(entered["ok"]); self.assertTrue(entered["connected"]); self.assertTrue(entered["entered"])
        self.assertEqual(entered["region"]["name"], "FakeRegion")
        self.assertEqual(entered["region"]["handle"], 123456789)
        self.assertEqual(entered["position"], [128.5, 64.25, 25.0])
        self.assertEqual(entered["channelVersion"], "FakeSim 1.0")
        self.assertTrue(entered["circuit"]["movementComplete"])
        self.assertEqual(entered["capabilities"]["names"], ["EventQueueGet", "GetMesh", "GetTexture"])
        self.assertEqual(entered["capabilities"]["count"], 3)
        text = json.dumps(entered)
        for secret in ("cap-secret-token", "seed-secret-value", "sess-secret-value",
                       "secure-secret-value", PASSWORD, token):
            self.assertNotIn(secret, text)
        # Status includes region name + after a moment the chat event arrives.
        time.sleep(0.15)
        code, status = self.request("GET", f"/sl/region/status?webSession={token}")
        self.assertEqual(code, 200)
        self.assertTrue(status["connected"])
        self.assertEqual(status["region"]["name"], "FakeRegion")
        self.assertEqual(status["chats"][-1]["fromName"], "Alice")
        self.assertEqual(status["chats"][-1]["message"], "hi from region")
        # Session status now reports the real region name and entered=true.
        code, sstat = self.request("GET", f"/sl/session/status?webSession={token}")
        self.assertEqual(code, 200)
        self.assertTrue(sstat["entered"])
        self.assertEqual(sstat["region"]["name"], "FakeRegion")
        self.assertEqual(sstat["region"]["access"], "Ahern")
        # Enter again is idempotent while connected.
        code, again = self.request("POST", "/sl/enter", {"webSession": token})
        self.assertEqual(code, 200)
        self.assertEqual(len(FakeRegionClient.instances), 1)
        # Logout stops the circuit and removes the session; no secrets in logs.
        code, out = self.request("POST", "/sl/logout", {"webSession": token})
        self.assertEqual(code, 200); self.assertTrue(out["removed"])
        self.assertEqual(FakeRegionClient.instances[0].logout_calls, 1)
        self.assertEqual(self.request("GET", f"/sl/region/status?webSession={token}")[0], 404)
        log_text = buf.getvalue()
        for secret in (PASSWORD, token, "seed-secret-value", "cap-secret-token"):
            self.assertNotIn(secret, log_text)

    def test_enter_unknown_session_and_timeout(self):
        code, body = self.request("POST", "/sl/enter", {"webSession": "nope"})
        self.assertEqual(code, 404)
        self.assertFalse(body["ok"])
        token, _ = self.login()
        FakeRegionClient.fail = True
        code, body = self.request("POST", "/sl/enter", {"webSession": token})
        self.assertEqual(code, 504)
        self.assertFalse(body["ok"]); self.assertFalse(body["connected"])
        self.assertEqual(body["error"], "region_connect_timeout")
        code, body = self.request("GET", f"/sl/region/status?webSession={token}")
        self.assertEqual(code, 200); self.assertFalse(body["connected"])
        # Retry after failure is allowed once circuit works.
        FakeRegionClient.fail = False
        code, body = self.request("POST", "/sl/enter", {"webSession": token})
        self.assertEqual(code, 200); self.assertTrue(body["connected"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
