"""Tests for the SL login gateway (LLSD, redirects, MFA, TOS, secret redaction)."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway import llsd
from gateway.sl_login import (
    LoginRequest, SlLoginInputError, login_to_simulator, public_login_result,
)
from gateway.sl_login_gateway import make_server

PASSWORD = "SuperSecret!pw-123"
USERNAME = "TestAlt Resident"


def ok_response(**overrides):
    resp = {
        "status": "Complete",
        "responses": {
            "login": "true",
            "agent_id": "11111111-2222-4333-8444-555555555555",
            "session_id": "sess-secret-value",
            "secure_session_id": "secure-secret-value",
            "circuit_code": 4242,
            "sim_ip": "203.0.113.10",
            "sim_port": 13000,
            "region_x": 1000,
            "region_y": 1001,
            "region_handle": "4294967296000",
            "look_at": "128 128 25",
            "start_location": "last",
            "agent_region_access": "Ahern",
            "seed_capability": "https://sim.example/seed-secret-value",
            "display_name": "TestAlt Resident",
            "home": {"region_handle": "4294967296000", "position": "128 128 25"},
            "inventory-root": [{"folder_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"}],
            "buddy-list": [],
        },
    }
    resp["responses"].update(overrides)
    return resp


class MockLoginHandler(BaseHTTPRequestHandler):
    requests: list[dict] = []
    script: list[tuple[str, dict]] = []
    base_url = ""

    def log_message(self, fmt, *args):
        pass

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(n)
        try:
            body = llsd.loads(raw)
        except Exception:
            body = None
        MockLoginHandler.requests.append({
            "path": self.path,
            "ctype": self.headers.get("Content-Type", ""),
            "accept": self.headers.get("Accept", ""),
            "ua": self.headers.get("User-Agent", ""),
            "body": body,
            "raw": raw,
        })
        if not MockLoginHandler.script:
            self.send_response(500)
            self.end_headers()
            return
        target, payload = MockLoginHandler.script.pop(0)
        assert self.path == target, f"unexpected path {self.path} != {target}"
        if isinstance(payload, bytes):
            out = payload.replace(b"{BASE}", MockLoginHandler.base_url.encode())
            ctype = "application/llsd+xml"
            code = 200
        else:
            if "{BASE}" in json.dumps(payload, default=str):
                # replace placeholder inside next_url values
                def fix(v):
                    if isinstance(v, str):
                        return v.replace("{BASE}", MockLoginHandler.base_url)
                    if isinstance(v, dict):
                        return {k: fix(x) for k, x in v.items()}
                    if isinstance(v, list):
                        return [fix(x) for x in v]
                    return v
                payload = fix(payload)
            # Real login.cgi answers XML-RPC with the responses struct flat.
            struct = payload["responses"] if isinstance(payload, dict) and "responses" in payload else payload
            out = llsd.dumps(struct)
            ctype = "application/llsd+xml"
            code = 200
        if isinstance(payload, tuple):  # ("status", code)
            code = payload[1]
            out = b"server error"
            ctype = "text/plain"
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class GatewayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = ThreadingHTTPServer(("127.0.0.1", 0), MockLoginHandler)
        cls.mock_port = cls.mock.server_address[1]
        MockLoginHandler.base_url = f"http://127.0.0.1:{cls.mock_port}"
        cls.mock_thread = threading.Thread(target=cls.mock.serve_forever, daemon=True)
        cls.mock_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.mock.shutdown()
        cls.mock.server_close()

    def setUp(self):
        MockLoginHandler.requests = []
        MockLoginHandler.script = []
        self.gw = make_server("127.0.0.1", 0,
                              login_url=f"http://127.0.0.1:{self.mock_port}/login.cgi",
                              timeout=5.0)
        self.gw_port = self.gw.server_address[1]
        self.thread = threading.Thread(target=self.gw.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.gw.shutdown()
        self.gw.server_close()

    def post(self, path, payload, content_type="application/json"):
        raw = json.dumps(payload).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.gw_port}{path}", data=raw, method="POST",
            headers={"Content-Type": content_type})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def get(self, path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.gw_port}{path}", timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    # ---- unit-level ----
    def test_llsd_roundtrip(self):
        value = {"a": 1, "b": "x & < y 中文", "c": True, "d": 2.5, "e": None,
                 "arr": [1, "two", {"nested": False}], "empty": {}}
        self.assertEqual(llsd.loads(llsd.dumps(value)), value)
        with self.assertRaises(ValueError):
            llsd.loads(b"<not-llsd><x/></not-llsd>")

    def test_request_payload_matches_viewer_shape(self):
        req = LoginRequest(USERNAME, PASSWORD, grid="agni")
        payload = req.build_payload()
        self.assertEqual(payload["method"], "login_to_simulator")
        params = payload["params"]
        self.assertEqual(params["first"], "TestAlt")
        self.assertEqual(params["last"], "Resident")
        import hashlib
        self.assertEqual(params["passwd"], "$1$" + hashlib.md5(PASSWORD.encode()).hexdigest())
        self.assertNotIn(PASSWORD, json.dumps(payload))
        self.assertIs(params["agree_to_tos"], False)
        self.assertIs(params["read_critical"], False)
        self.assertEqual(params["token"], "")
        self.assertIn("inventory-skeleton", payload["options"])
        self.assertIn("global-textures", payload["options"])
        self.assertRegex(params["mac"], r"^[0-9a-f]{32}$")

    def test_http_url_refused_for_non_loopback(self):
        with self.assertRaises(SlLoginInputError):
            LoginRequest("a", "b", login_url="http://example.com/login.cgi").resolve_url()
        self.assertEqual(LoginRequest("a", "b", login_url="https://example.com/login.cgi").resolve_url(),
                         "https://example.com/login.cgi")

    def test_public_projection_hides_secrets(self):
        result = {"status": "online", "agent_id": "agent-1", "session_id": "sess-secret",
                  "secure_session_id": "sec-secret", "seed_capability": "seed-secret",
                  "display_name": "Alt", "region_x": 1, "region_y": 2,
                  "circuit_code": 9, "home": {}, "raw_keys": ["login"]}
        pub = public_login_result(result)
        text = json.dumps(pub)
        for secret in ("sess-secret", "sec-secret", "seed-secret"):
            self.assertNotIn(secret, text)
        self.assertTrue(pub["ok"])
        self.assertTrue(pub["capabilities"]["seedPresent"])

    # ---- HTTP gateway flow ----
    def test_login_success_full_flow_and_secret_storage(self):
        MockLoginHandler.script = [("/login.cgi", ok_response())]
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            code, body = self.post("/sl/login", {"username": USERNAME, "password": PASSWORD})
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "online")
        self.assertEqual(body["displayName"], "TestAlt Resident")
        self.assertEqual(body["region"]["x"], 1000)
        self.assertEqual(body["region"]["name"], "")
        self.assertEqual(body["region"]["access"], "Ahern")
        self.assertTrue(body["capabilities"]["seedPresent"])
        self.assertTrue(body["capabilities"]["sessionPresent"])
        self.assertTrue(body["webSession"])
        text = json.dumps(body)
        for secret in ("sess-secret-value", "secure-secret-value", "seed-secret-value", PASSWORD):
            self.assertNotIn(secret, text)
        # mock got LLSD XML request with viewer headers and credentials
        self.assertEqual(len(MockLoginHandler.requests), 1)
        got = MockLoginHandler.requests[0]
        self.assertEqual(got["ctype"], "application/llsd+xml")
        self.assertIn("application/llsd+xml", got["accept"])
        import hashlib
        self.assertEqual(got["body"]["passwd"], "$1$" + hashlib.md5(PASSWORD.encode()).hexdigest())
        self.assertEqual(got["body"]["first"], "TestAlt")
        self.assertEqual(got["body"]["last"], "Resident")
        self.assertIn("inventory-skeleton", got["body"]["options"])
        self.assertIs(got["body"]["agree_to_tos"], False)
        self.assertIs(got["body"]["extended_errors"], True)
        # full credentials are kept only in gateway memory
        rec = self.gw.gateway.sessions.get(body["webSession"])
        self.assertIsNotNone(rec)
        self.assertEqual(rec["session_id"], "sess-secret-value")
        self.assertEqual(rec["secure_session_id"], "secure-secret-value")
        self.assertTrue(rec["seed_capability"].endswith("seed-secret-value"))
        # health/session status expose no secrets
        hcode, health = self.get("/health")
        self.assertEqual(hcode, 200)
        self.assertEqual(health["sessions"], 1)
        scode, status = self.get(f"/sl/session/status?webSession={body['webSession']}")
        self.assertEqual(scode, 200)
        self.assertTrue(status["hasSeedCapability"])
        self.assertNotIn("seed-secret-value", json.dumps(status))
        # logs never contain password, session token, seeds or query tokens
        log_text = buf.getvalue()
        for secret in (PASSWORD, "sess-secret-value", "secure-secret-value", "seed-secret-value",
                       body["webSession"]):
            self.assertNotIn(secret, log_text)
        # logout removes session
        lcode, lbody = self.post("/sl/logout", {"webSession": body["webSession"]})
        self.assertEqual(lcode, 200)
        self.assertTrue(lbody["removed"])
        self.assertEqual(self.gw.gateway.sessions.count(), 0)

    def test_mfa_challenge_then_token_retry(self):
        MockLoginHandler.script = [
            ("/login.cgi", {"status": "Complete", "responses": {
                "login": "false", "reason": "mfa_challenge", "message_id": "MFA_PROMPT",
                "mfa_hash": "mfa-hash-abc", "extended_errors": True}}),
            ("/login.cgi", ok_response()),
        ]
        code, body = self.post("/sl/login", {
            "username": USERNAME, "password": PASSWORD, "mfa_hash": ""})
        self.assertEqual(code, 200)
        self.assertFalse(body["ok"])
        self.assertEqual(body["status"], "mfa_challenge")
        self.assertEqual(body["mfa_hash"], "mfa-hash-abc")
        self.assertEqual(body.get("reason"), "mfa_challenge")
        self.assertNotIn(PASSWORD, json.dumps(body))
        # retry with whitespace-containing 6-digit token (viewer strips whitespace)
        code2, body2 = self.post("/sl/login", {
            "username": USERNAME, "password": PASSWORD, "token": "123 456",
            "mfa_hash": body["mfa_hash"]})
        self.assertEqual(code2, 200)
        self.assertTrue(body2["ok"])
        self.assertEqual(len(MockLoginHandler.requests), 2)
        p1 = MockLoginHandler.requests[0]["body"]
        p2 = MockLoginHandler.requests[1]["body"]
        self.assertEqual(p1["token"], "")
        self.assertEqual(p1["mfa_hash"], "")
        self.assertEqual(p2["token"], "123456")
        self.assertEqual(p2["mfa_hash"], "mfa-hash-abc")

    def test_tos_and_critical_require_flags(self):
        MockLoginHandler.script = [
            ("/login.cgi", {"status": "Complete", "responses": {
                "login": "false", "reason": "tos", "message": "Please agree to TOS",
                "message_id": "TOS_MESSAGE", "message_args": {"MESSAGE": "..."}}}),
            ("/login.cgi", {"status": "Complete", "responses": {
                "login": "false", "reason": "critical", "message": "Important notice",
                "message_id": "CRITICAL_MESSAGE"}}),
            ("/login.cgi", ok_response()),
        ]
        _, r1 = self.post("/sl/login", {"username": USERNAME, "password": PASSWORD})
        self.assertEqual((r1["ok"], r1["status"]), (False, "tos"))
        _, r2 = self.post("/sl/login", {"username": USERNAME, "password": PASSWORD, "accept_tos": True})
        self.assertEqual((r2["ok"], r2["status"]), (False, "critical"))
        _, r3 = self.post("/sl/login", {"username": USERNAME, "password": PASSWORD,
                                        "accept_tos": True, "read_critical": True})
        self.assertEqual((r3["ok"], r3["status"]), (True, "online"))
        reqs = [r["body"] for r in MockLoginHandler.requests]
        self.assertEqual([r["agree_to_tos"] for r in reqs], [False, True, True])
        self.assertEqual([r["read_critical"] for r in reqs], [False, False, True])

    def test_redirect_is_followed(self):
        MockLoginHandler.script = [
            ("/login.cgi", {"status": "Complete", "responses": {
                "login": "indeterminate", "next_url": "{BASE}/redirected.cgi",
                "next_method": "login_to_simulator"}}),
            ("/redirected.cgi", ok_response()),
        ]
        code, body = self.post("/sl/login", {"username": USERNAME, "password": PASSWORD})
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual([r["path"] for r in MockLoginHandler.requests],
                         ["/login.cgi", "/redirected.cgi"])
        self.assertEqual(MockLoginHandler.requests[1]["body"]["first"], "TestAlt")

    def test_bad_password_reports_key_reason(self):
        MockLoginHandler.script = [("/login.cgi", {"status": "Complete", "responses": {
            "login": "false", "reason": "key", "message": "Bad credentials", "message_id": "KEY"}})]
        code, body = self.post("/sl/login", {"username": USERNAME, "password": "wrong"})
        self.assertEqual(code, 200)
        self.assertFalse(body["ok"])
        self.assertEqual(body["status"], "failed")
        self.assertEqual(body["reason"], "key")
        self.assertNotIn("wrong", json.dumps(body))

    def test_invalid_response_502_without_credential_leak(self):
        MockLoginHandler.script = [("/login.cgi", b"<not-llsd><broken")]
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            code, body = self.post("/sl/login", {"username": USERNAME, "password": PASSWORD})
        self.assertEqual(code, 502)
        self.assertEqual(body["status"], "protocol_error")
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertNotIn(PASSWORD, buf.getvalue())

    def test_validation_and_not_found(self):
        code, body = self.post("/sl/login", {"username": "", "password": "x"})
        self.assertEqual(code, 400)
        self.assertEqual(body["error"], "username_required")
        code, body = self.post("/sl/login", {"username": "a", "password": ""})
        self.assertEqual(code, 400)
        self.assertEqual(body["error"], "password_required")
        code, body = self.post("/sl/login", {"username": "a", "password": "x", "grid": "evil"})
        self.assertEqual(code, 400)
        self.assertIn("unknown grid", body["error"])
        self.assertEqual(len(MockLoginHandler.requests), 0)
        code, _ = self.post("/sl/login", {"username": "a", "password": "x"}, content_type="text/plain")
        self.assertEqual(code, 415)
        code, body = self.get("/sl/session/status?webSession=nope")
        self.assertEqual(code, 404)
        code, body = self.get("/nope")
        self.assertEqual(code, 404)
        code, body = self.post("/nope", {"x": 1})
        self.assertEqual(code, 404)

    def test_gateway_health(self):
        code, body = self.get("/health")
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["service"], "webviewer-sl-gateway")
        self.assertEqual(body["grids"], ["agni", "aditi"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
