#!/usr/bin/env python3
"""Local HTTP login gateway for WebViewer: authenticates to Second Life login.cgi.

Endpoints (JSON):
  GET  /health           service info + in-memory session count
  POST /sl/login         {username,password,grid?,start?,accept_tos?,read_critical?,token?,mfa_hash?}
  POST /sl/enter         {webSession[, timeout?]}  login -> UDP circuit + RegionHandshake + CAPS
  POST /sl/logout        {webSession}
  GET  /sl/session/status?webSession=...  (non-secret summary of stored session)
  GET  /sl/region/status?webSession=...   (live region circuit / position / CAPS summary)

Security model:
  * credentials are forwarded only to Linden's login.cgi and never stored;
  * full session credentials (session_id, secure_session_id, seed_capability)
    stay in this process's memory, keyed by an opaque webSession token;
  * request bodies / passwords / MFA tokens are never logged.
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from gateway import __version__
    from gateway.sl_login import (
        GRID_ALIASES, LoginRequest, SlLoginError, SlLoginInputError, SlLoginProtocolError,
        SlLoginTransportError, login_to_simulator, public_login_result,
    )
    from gateway.sl_region_session import RegionSession
else:
    from . import __version__
    from .sl_login import (
        GRID_ALIASES, LoginRequest, SlLoginError, SlLoginInputError, SlLoginProtocolError,
        SlLoginTransportError, login_to_simulator, public_login_result,
    )
    from .sl_region_session import RegionSession

MAX_BODY_BYTES = 64 * 1024
LOGIN_FIELDS = ("username", "password", "grid", "start", "accept_tos", "read_critical",
                "token", "mfa_hash")


class SessionStore:
    """In-memory store of full SL session credentials (never written to disk)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}

    def store(self, result: dict[str, Any]) -> str:
        token = secrets.token_urlsafe(24)
        record = {
            "created_at": time.time(),
            "agent_id": result.get("agent_id", ""),
            "display_name": result.get("display_name", ""),
            "session_id": result.get("session_id", ""),
            "secure_session_id": result.get("secure_session_id", ""),
            "circuit_code": result.get("circuit_code"),
            "sim_ip": result.get("sim_ip", ""),
            "sim_port": result.get("sim_port"),
            "region_x": result.get("region_x"),
            "region_y": result.get("region_y"),
            "region_handle": result.get("region_handle", ""),
            "seed_capability": result.get("seed_capability", ""),
            "agent_region_access": result.get("agent_region_access", ""),
            "start_location": result.get("start_location", ""),
            "home": result.get("home", {}),
            "login_at": time.time(),
            "region_session": None,
        }
        with self._lock:
            self._sessions[token] = record
        return token

    def get(self, token: str) -> dict[str, Any] | None:
        with self._lock:
            return self._sessions.get(token)

    def remove(self, token: str) -> bool:
        with self._lock:
            return self._sessions.pop(token, None) is not None

    def count(self) -> int:
        with self._lock:
            return len(self._sessions)


class LoginGateway:
    """Business logic separated from HTTP for unit tests / embedding."""

    def __init__(self, *, default_grid: str = "agni", login_url: str | None = None,
                 http_post=None, timeout: float = 30.0,
                 region_client_factory=None, caps_fetcher=None,
                 region_connect_timeout: float = 12.0, caps_timeout: float = 12.0) -> None:
        self.default_grid = default_grid
        self.login_url = login_url  # optional override (loopback mock only if http)
        self.http_post = http_post
        self.timeout = timeout
        self.region_client_factory = region_client_factory
        self.caps_fetcher = caps_fetcher
        self.region_connect_timeout = region_connect_timeout
        self.caps_timeout = caps_timeout
        self.sessions = SessionStore()

    def handle_login(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if not isinstance(payload, dict):
            return 400, {"ok": False, "status": "error", "error": "invalid_json_object"}
        username = payload.get("username")
        password = payload.get("password")
        if not isinstance(username, str) or not username.strip():
            return 400, {"ok": False, "status": "error", "error": "username_required"}
        if not isinstance(password, str) or password == "":
            return 400, {"ok": False, "status": "error", "error": "password_required"}
        grid = payload.get("grid") or self.default_grid
        if not isinstance(grid, str) or grid.strip().lower() not in GRID_ALIASES:
            return 400, {"ok": False, "status": "error", "error": "unknown grid (use agni / aditi)"}
        start = payload.get("start") if isinstance(payload.get("start"), str) else "last"
        token = payload.get("token") if isinstance(payload.get("token"), str) else ""
        mfa_hash = payload.get("mfa_hash") if isinstance(payload.get("mfa_hash"), str) else ""
        try:
            req = LoginRequest(
                username=username,
                password=password,
                grid=grid,
                start=start,
                token=token,
                mfa_hash=mfa_hash,
                accept_tos=bool(payload.get("accept_tos")),
                read_critical=bool(payload.get("read_critical")),
                login_url=self.login_url,
                timeout=self.timeout,
                http_post=self.http_post,
            )
            result = login_to_simulator(req)
        except SlLoginInputError as exc:
            return 400, {"ok": False, "status": "error", "error": str(exc)}
        except SlLoginTransportError as exc:
            return 502, {"ok": False, "status": "transport_error", "error": str(exc)}
        except SlLoginProtocolError as exc:
            return 502, {"ok": False, "status": "protocol_error", "error": str(exc)}
        except SlLoginError as exc:
            return 502, {"ok": False, "status": "error", "error": str(exc)}

        if result.get("status") == "online":
            web_session = self.sessions.store(result)
            public = public_login_result(result)
            public["webSession"] = web_session
            return 200, {"ok": True, **public}
        return 200, public_login_result(result)

    def handle_enter(self, payload: dict[str, Any], *, timeout: float | None = None) -> tuple[int, dict[str, Any]]:
        token = payload.get("webSession") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            return 400, {"ok": False, "error": "webSession_required"}
        session = self.sessions.get(token)
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}
        existing: RegionSession | None = session.get("region_session")
        if existing is not None and existing.public_state().get("connected"):
            return 200, existing.public_state()
        if existing is not None:
            existing.stop()
        region = RegionSession(
            session,
            client_factory=self.region_client_factory,
            caps_fetcher=self.caps_fetcher,
            connect_timeout=self.region_connect_timeout if timeout is None else max(0.1, min(float(timeout), 30.0)),
            caps_timeout=self.caps_timeout,
        )
        session["region_session"] = region
        state = region.start(timeout=self.region_connect_timeout if timeout is None else max(0.1, min(float(timeout), 30.0)))
        if state.get("connected"):
            return 200, {**state, "entered": True}
        return 504, {**state, "ok": False, "entered": False, "error": "region_connect_timeout"}

    def handle_region_status(self, token: str) -> tuple[int, dict[str, Any]]:
        session = self.sessions.get(token) if token else None
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}
        region: RegionSession | None = session.get("region_session")
        if region is None:
            return 200, {"ok": True, "entered": False, "connected": False, "status": "not_entered"}
        return 200, {**region.public_state(), "entered": bool(region.public_state().get("connected"))}

    def handle_logout(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = payload.get("webSession") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            return 400, {"ok": False, "error": "webSession_required"}
        session = self.sessions.get(token)
        if session and session.get("region_session") is not None:
            try:
                session["region_session"].stop()
            except Exception:  # noqa: BLE001 - logout must still remove session
                pass
            session["region_session"] = None
        removed = self.sessions.remove(token)
        return 200, {"ok": True, "removed": removed}

    def handle_session_status(self, token: str) -> tuple[int, dict[str, Any]]:
        session = self.sessions.get(token) if token else None
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}
        region_session = session.get("region_session")
        region_state = region_session.public_state() if region_session is not None else None
        return 200, {
            "ok": True,
            "agentId": session["agent_id"],
            "displayName": session["display_name"],
            "region": {
                "x": session["region_x"], "y": session["region_y"],
                "name": (region_state or {}).get("region", {}).get("name", ""),
                "access": session["agent_region_access"],
            },
            "hasSeedCapability": bool(session["seed_capability"]),
            "entered": bool(region_state and region_state.get("connected")),
            "createdAt": session["created_at"],
        }


class GatewayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, gateway: LoginGateway):
        self.gateway = gateway
        super().__init__(server_address, GatewayHandler)


class GatewayHandler(BaseHTTPRequestHandler):
    server_version = f"WebViewerSLGateway/{__version__}"

    def log_message(self, fmt: str, *args) -> None:  # never log bodies or query strings
        sys.stderr.write(f"[sl-gateway] {self.address_string()} {fmt % args}\n")

    def log_request(self, code="-", size="-") -> None:
        # Path only: no query string (webSession token) and no request body.
        path = self.path.split("?", 1)[0]
        sys.stderr.write(f"[sl-gateway] {self.address_string()} {self.command} {path} {code}\n")

    def _send_json(self, code: int, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> tuple[int, dict[str, Any] | None]:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype and ctype != "application/json":
            return 415, None
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return 400, None
        if length <= 0:
            return 400, None
        if length > MAX_BODY_BYTES:
            return 413, None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return 400, None
        if not isinstance(data, dict):
            return 400, None
        return 0, data

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        gw: LoginGateway = self.server.gateway  # type: ignore[attr-defined]
        if path == "/health":
            self._send_json(200, {
                "ok": True, "service": "webviewer-sl-gateway", "version": __version__,
                "grids": ["agni", "aditi"], "sessions": gw.sessions.count(),
            })
            return
        if path in ("/sl/session/status", "/sl/region/status"):
            query = self.path.split("?", 1)[1] if "?" in self.path else ""
            token = ""
            for pair in query.split("&"):
                if pair.startswith("webSession="):
                    token = pair.split("=", 1)[1]
            if path == "/sl/session/status":
                code, obj = gw.handle_session_status(token)
            else:
                code, obj = gw.handle_region_status(token)
            self._send_json(code, obj)
            return
        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        gw: LoginGateway = self.server.gateway  # type: ignore[attr-defined]
        if path not in ("/sl/login", "/sl/logout", "/sl/enter"):
            self._send_json(404, {"ok": False, "error": "not_found"})
            return
        code, payload = self._read_json()
        if code != 0 or payload is None:
            self._send_json(code or 400, {"ok": False, "status": "error", "error": "invalid_body"})
            return
        if path == "/sl/login":
            code, obj = gw.handle_login(payload)
        elif path == "/sl/enter":
            code, obj = gw.handle_enter(payload)
        else:
            code, obj = gw.handle_logout(payload)
        self._send_json(code, obj)


def make_server(host: str = "127.0.0.1", port: int = 8789, **gateway_kwargs) -> GatewayHTTPServer:
    gateway = LoginGateway(**gateway_kwargs)
    return GatewayHTTPServer((host, port), gateway)


def main() -> int:
    ap = argparse.ArgumentParser(description="WebViewer SL login gateway")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8789)
    ap.add_argument("--grid", default="agni", choices=["agni", "aditi"])
    ap.add_argument("--login-url", default=None, help="override login.cgi URL (http allowed only for loopback)")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--region-timeout", type=float, default=12.0)
    ap.add_argument("--caps-timeout", type=float, default=12.0)
    args = ap.parse_args()
    srv = make_server(args.host, args.port, default_grid=args.grid, login_url=args.login_url,
                      timeout=args.timeout, region_connect_timeout=args.region_timeout,
                      caps_timeout=args.caps_timeout)
    print(f"webviewer-sl-gateway listening on http://{args.host}:{args.port} (grid={args.grid})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
