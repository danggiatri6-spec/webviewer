#!/usr/bin/env python3
"""Local HTTP login gateway for WebViewer: authenticates to Second Life login.cgi.

Endpoints (JSON):
  GET  /health           service info + in-memory session count
  POST /sl/login         {username,password,grid?,start?,accept_tos?,read_critical?,token?,mfa_hash?}
  POST /sl/enter         {webSession[, timeout?]}  login -> UDP circuit + RegionHandshake + CAPS
  POST /sl/logout        {webSession}
  GET  /sl/session/status?webSession=...  (non-secret summary of stored session)
  GET  /sl/region/status?webSession=...   (live region circuit / position / CAPS summary)
  GET  /sl/world/snapshot?webSession=...  (prioritized SL objects, avatars, water height)
  POST /sl/chat          {webSession, message, type?, channel?}
  POST /sl/control       {webSession, controlFlags?, yaw?, pitch?}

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
    from gateway.sl_mesh import SlMeshError, SlMeshPipeline
    from gateway.sl_textures import SlTextureError, SlTexturePipeline
else:
    from . import __version__
    from .sl_login import (
        GRID_ALIASES, LoginRequest, SlLoginError, SlLoginInputError, SlLoginProtocolError,
        SlLoginTransportError, login_to_simulator, public_login_result,
    )
    from .sl_mesh import SlMeshError, SlMeshPipeline
    from .sl_region_session import RegionSession
    from .sl_textures import SlTextureError, SlTexturePipeline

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
            "inventory_root": result.get("inventory_root") if isinstance(result.get("inventory_root"), list) else [],
            "inventory_skeleton": result.get("inventory_skeleton") if isinstance(result.get("inventory_skeleton"), list) else [],
            "initial_outfit": result.get("initial_outfit") if isinstance(result.get("initial_outfit"), list) else [],
            "buddy_list": result.get("buddy_list") if isinstance(result.get("buddy_list"), list) else [],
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
                 region_connect_timeout: float = 12.0, caps_timeout: float = 12.0,
                 texture_pipeline: SlTexturePipeline | None = None,
                 mesh_pipeline: SlMeshPipeline | None = None,
                 eq_http_post=None, enable_event_queue: bool = True) -> None:
        self.default_grid = default_grid
        self.login_url = login_url  # optional override (loopback mock only if http)
        self.http_post = http_post
        self.timeout = timeout
        self.region_client_factory = region_client_factory
        self.caps_fetcher = caps_fetcher
        self.region_connect_timeout = region_connect_timeout
        self.caps_timeout = caps_timeout
        self.texture_pipeline = texture_pipeline or SlTexturePipeline()
        self.mesh_pipeline = mesh_pipeline or SlMeshPipeline()
        self.eq_http_post = eq_http_post
        self.enable_event_queue = bool(enable_event_queue)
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
            texture_pipeline=self.texture_pipeline,
            mesh_pipeline=self.mesh_pipeline,
            eq_http_post=self.eq_http_post,
            enable_event_queue=self.enable_event_queue,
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

    def handle_world_snapshot(self, token: str, params: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        session = self.sessions.get(token) if token else None
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}
        region: RegionSession | None = session.get("region_session")
        if region is None or not region.public_state().get("connected"):
            return 409, {"ok": False, "error": "not_in_region"}
        qp = params or {}
        try:
            max_objects = int(qp.get("maxObjects", "200"))
        except ValueError:
            max_objects = 200
        try:
            max_distance = float(qp.get("maxDistance", "96"))
        except ValueError:
            max_distance = 96.0
        adblock_raw = (qp.get("adblock", "1") or "1").strip().lower()
        adblock = adblock_raw not in ("0", "false", "no", "off")
        return 200, region.world_snapshot(
            max_objects=max_objects, max_distance=max_distance, adblock=adblock,
        )

    def handle_world_terrain(self, token: str, params: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        session = self.sessions.get(token) if token else None
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}
        region: RegionSession | None = session.get("region_session")
        if region is None or not region.public_state().get("connected"):
            return 409, {"ok": False, "error": "not_in_region"}
        qp = params or {}
        try:
            step = int(qp.get("step", "4"))
        except ValueError:
            step = 4
        return 200, region.terrain_snapshot(step=step)

    def handle_texture(self, token: str, params: dict[str, str] | None = None) -> tuple[int, bytes | dict[str, Any], dict[str, str]]:
        session = self.sessions.get(token) if token else None
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}, {}
        region: RegionSession | None = session.get("region_session")
        if region is None or not region.public_state().get("connected"):
            return 409, {"ok": False, "error": "not_in_region"}, {}
        qp = params or {}
        tex_id = qp.get("id", "")
        tier = qp.get("tier", "P2")
        try:
            webp, hdrs = region.fetch_texture_webp(tex_id, tier=tier)
            return 200, webp, hdrs
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}, {}
        except SlTextureError as exc:
            return 502, {"ok": False, "error": str(exc)}, {}
        except Exception as exc:  # noqa: BLE001
            return 502, {"ok": False, "error": type(exc).__name__}, {}

    def handle_chat(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = payload.get("webSession") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            return 400, {"ok": False, "error": "webSession_required"}
        message = payload.get("message")
        if not isinstance(message, str) or not message.strip():
            return 400, {"ok": False, "error": "message_required"}
        if len(message.encode("utf-8")) > 1022:
            return 400, {"ok": False, "error": "message_too_long"}
        session = self.sessions.get(token)
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}
        region: RegionSession | None = session.get("region_session")
        if region is None or not region.public_state().get("connected"):
            return 409, {"ok": False, "error": "not_in_region"}
        chat_type = int(payload.get("type", 1))
        if chat_type not in (0, 1, 2):
            return 400, {"ok": False, "error": "invalid_chat_type"}
        channel = int(payload.get("channel", 0))
        try:
            res = region.send_chat(message.strip(), chat_type=chat_type, channel=channel)
            return 200, res
        except Exception as exc:  # noqa: BLE001
            return 502, {"ok": False, "error": type(exc).__name__}

    def handle_touch(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = payload.get("webSession") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            return 400, {"ok": False, "error": "webSession_required"}
        try:
            local_id = int(payload.get("localId"))
            if local_id <= 0:
                raise ValueError()
        except (TypeError, ValueError):
            return 400, {"ok": False, "error": "invalid_local_id"}
        session = self.sessions.get(token)
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}
        region: RegionSession | None = session.get("region_session")
        if region is None or not region.public_state().get("connected"):
            return 409, {"ok": False, "error": "not_in_region"}
        try:
            return 200, region.touch_object(local_id)
        except Exception as exc:  # noqa: BLE001
            return 502, {"ok": False, "error": type(exc).__name__}

    def handle_mesh(self, token: str, params: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        session = self.sessions.get(token) if token else None
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}
        region: RegionSession | None = session.get("region_session")
        if region is None or not region.public_state().get("connected"):
            return 409, {"ok": False, "error": "not_in_region"}
        qp = params or {}
        try:
            return 200, region.fetch_mesh(qp.get("id", ""), tier=qp.get("tier", "P2"))
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        except SlMeshError as exc:
            return 502, {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return 502, {"ok": False, "error": type(exc).__name__}

    def handle_sit(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = payload.get("webSession") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            return 400, {"ok": False, "error": "webSession_required"}
        session = self.sessions.get(token)
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}
        region: RegionSession | None = session.get("region_session")
        if region is None or not region.public_state().get("connected"):
            return 409, {"ok": False, "error": "not_in_region"}
        stand = bool(payload.get("stand"))
        target_id = payload.get("targetId")
        try:
            return 200, region.sit_or_stand(str(target_id) if target_id else None, stand=stand)
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return 502, {"ok": False, "error": type(exc).__name__}

    def handle_teleport(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = payload.get("webSession") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            return 400, {"ok": False, "error": "webSession_required"}
        session = self.sessions.get(token)
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}
        region: RegionSession | None = session.get("region_session")
        if region is None or not region.public_state().get("connected"):
            return 409, {"ok": False, "error": "not_in_region"}
        try:
            handle = int(payload["regionHandle"])
            pos = payload.get("position") or [128.0, 128.0, 25.0]
            pos3 = (float(pos[0]), float(pos[1]), float(pos[2]))
            la = payload.get("lookAt") or [1.0, 0.0, 0.0]
            la3 = (float(la[0]), float(la[1]), float(la[2]))
        except (KeyError, IndexError, TypeError, ValueError):
            return 400, {"ok": False, "error": "invalid_teleport_params"}
        try:
            return 200, region.teleport(handle, pos3, la3)
        except Exception as exc:  # noqa: BLE001
            return 502, {"ok": False, "error": type(exc).__name__}

    def handle_teleport_home(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = str(payload.get("webSession") or "")
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is None:
            return 409, {"ok": False, "error": "not_in_region"}
        try:
            return 200, rs.teleport_home()
        except RuntimeError as exc:
            return 409, {"ok": False, "error": str(exc)}

    def handle_teleport_lure(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = str(payload.get("webSession") or "")
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is None:
            return 409, {"ok": False, "error": "not_in_region"}
        lure_id = str(payload.get("lureId") or "").strip()
        if not lure_id:
            return 400, {"ok": False, "error": "missing_lure_id"}
        try:
            return 200, rs.accept_teleport_lure(lure_id)
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        except RuntimeError as exc:
            return 409, {"ok": False, "error": str(exc)}

    def handle_teleport_slurl(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = str(payload.get("webSession") or "")
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is None:
            return 409, {"ok": False, "error": "not_in_region"}
        slurl = str(payload.get("slurl") or "").strip()
        if not slurl:
            return 400, {"ok": False, "error": "missing_slurl"}
        try:
            return 200, rs.teleport_slurl(slurl)
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        except LookupError as exc:
            return 404, {"ok": False, "error": str(exc)}
        except RuntimeError as exc:
            return 409, {"ok": False, "error": str(exc)}

    def handle_money_balance(self, token: str, params: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        if not token:
            return 400, {"ok": False, "error": "missing_session"}
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is None:
            return 409, {"ok": False, "error": "region_not_entered"}
        p = params or {}
        refresh = str(p.get("refresh", "0")).lower() in ("1", "true", "yes")
        return 200, rs.get_money_balance(refresh=refresh)

    def handle_inventory_tree(self, token: str) -> tuple[int, dict[str, Any]]:
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is not None:
            return 200, rs.get_inventory_tree()
        from .sl_inventory import build_inventory_tree
        tree = build_inventory_tree(rec.get("inventory_root"), rec.get("inventory_skeleton"))
        tree["capsAvailable"] = False
        tree["ok"] = True
        tree["source"] = "sl_login_only"
        return 200, tree

    def handle_inventory_folder(self, token: str, params: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is None:
            return 409, {"ok": False, "error": "not_in_region"}
        qparams = params or {}
        folder_id = str(qparams.get("folderId") or "").strip()
        if not folder_id:
            return 400, {"ok": False, "error": "missing_folder_id"}
        refresh = str(qparams.get("refresh") or "").lower() in ("1", "true", "yes")
        try:
            return 200, rs.get_inventory_folder(folder_id, force_refresh=refresh)
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        except RuntimeError as exc:
            return 502, {"ok": False, "error": str(exc)}

    def handle_social_friends(self, token: str) -> tuple[int, dict[str, Any]]:
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is not None:
            return 200, rs.get_social_friends()
        from .sl_social import build_friends_snapshot
        snap = build_friends_snapshot(rec.get("buddy_list"), set())
        snap["ok"] = True
        return 200, snap

    def handle_media_parcel(self, token: str, params: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is None:
            return 409, {"ok": False, "error": "not_in_region"}
        qparams = params or {}
        refresh = str(qparams.get("refresh") or "").lower() in ("1", "true", "yes")
        return 200, rs.get_parcel_media(refresh=refresh)

    def handle_pay_price(self, token: str, params: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        if not token:
            return 400, {"ok": False, "error": "missing_session"}
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is None:
            return 409, {"ok": False, "error": "region_not_entered"}
        p = params or {}
        object_id = str(p.get("objectId", "") or "").strip()
        refresh = str(p.get("refresh", "0")).lower() in ("1", "true", "yes")
        try:
            return 200, rs.get_pay_price(object_id, refresh=refresh)
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def handle_pay_prepare(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = str(payload.get("webSession", "") or "").strip()
        if not token:
            return 400, {"ok": False, "error": "missing_session"}
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is None:
            return 409, {"ok": False, "error": "region_not_entered"}
        dest_id = str(payload.get("destId", "") or "").strip()
        amount = payload.get("amount")
        is_object = bool(payload.get("isObject", True))
        description = str(payload.get("description", "") or "")
        try:
            res = rs.prepare_pay(dest_id, amount, is_object=is_object, description=description)
            return 200, res
        except RuntimeError as exc:
            return 409, {"ok": False, "error": str(exc)}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def handle_pay_confirm(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = str(payload.get("webSession", "") or "").strip()
        if not token:
            return 400, {"ok": False, "error": "missing_session"}
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is None:
            return 409, {"ok": False, "error": "region_not_entered"}
        confirm_token = str(payload.get("confirmToken", "") or "").strip()
        dest_id = str(payload.get("destId", "") or "").strip()
        amount = payload.get("amount")
        is_object = bool(payload.get("isObject", True))
        description = str(payload.get("description", "") or "")
        try:
            res = rs.confirm_pay(confirm_token, dest_id, amount, is_object=is_object, description=description)
            return 200, res
        except RuntimeError as exc:
            return 409, {"ok": False, "error": str(exc)}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def handle_dialog_reply(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = str(payload.get("webSession", "") or "").strip()
        if not token:
            return 400, {"ok": False, "error": "missing_session"}
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is None:
            return 409, {"ok": False, "error": "region_not_entered"}
        try:
            res = rs.reply_script_dialog(
                str(payload.get("objectId", "") or ""),
                int(payload.get("chatChannel", 0)),
                int(payload.get("buttonIndex", 0)),
                str(payload.get("buttonLabel", "") or ""),
                dialog_id=payload.get("dialogId"),
            )
            return 200, res
        except RuntimeError as exc:
            return 409, {"ok": False, "error": str(exc)}
        except (TypeError, ValueError) as exc:
            return 400, {"ok": False, "error": str(exc)}

    def handle_im(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = str(payload.get("webSession", "") or "").strip()
        if not token:
            return 400, {"ok": False, "error": "missing_session"}
        rec = self.sessions.get(token)
        if not rec:
            return 404, {"ok": False, "error": "unknown_session"}
        rs = rec.get("region_session")
        if rs is None:
            return 409, {"ok": False, "error": "region_not_entered"}
        try:
            res = rs.send_im(
                str(payload.get("toAgentId", "") or ""),
                str(payload.get("message", "") or ""),
                im_session_id=payload.get("imSessionId") or None,
                dialog=int(payload.get("dialog", 0)),
            )
            return 200, res
        except RuntimeError as exc:
            return 409, {"ok": False, "error": str(exc)}
        except (TypeError, ValueError) as exc:
            return 400, {"ok": False, "error": str(exc)}

    def handle_control(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = payload.get("webSession") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            return 400, {"ok": False, "error": "webSession_required"}
        session = self.sessions.get(token)
        if not session:
            return 404, {"ok": False, "error": "unknown_session"}
        region: RegionSession | None = session.get("region_session")
        if region is None or not region.public_state().get("connected"):
            return 409, {"ok": False, "error": "not_in_region"}
        try:
            flags = int(payload.get("controlFlags", 0))
            yaw = float(payload["yaw"]) if payload.get("yaw") is not None else None
            pitch = float(payload["pitch"]) if payload.get("pitch") is not None else None
        except (TypeError, ValueError):
            return 400, {"ok": False, "error": "invalid_control_params"}
        try:
            return 200, region.set_control(flags, yaw=yaw, pitch=pitch)
        except Exception as exc:  # noqa: BLE001
            return 502, {"ok": False, "error": type(exc).__name__}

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
        if path in ("/sl/session/status", "/sl/region/status", "/sl/world/snapshot", "/sl/world/terrain", "/sl/texture", "/sl/mesh", "/sl/money/balance", "/sl/pay/price", "/sl/inventory/tree", "/sl/inventory/folder", "/sl/social/friends", "/sl/media/parcel"):
            query = self.path.split("?", 1)[1] if "?" in self.path else ""
            qparams: dict[str, str] = {}
            for pair in query.split("&"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    qparams[k] = v
            token = qparams.get("webSession", "")
            if path == "/sl/texture":
                code, body, extra_hdrs = gw.handle_texture(token, qparams)
                if isinstance(body, (bytes, bytearray)):
                    self.send_response(code)
                    self.send_header("Content-Type", "image/webp")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "public, max-age=300")
                    for hk, hv in extra_hdrs.items():
                        self.send_header(hk, hv)
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self._send_json(code, body)
                return
            if path == "/sl/session/status":
                code, obj = gw.handle_session_status(token)
            elif path == "/sl/region/status":
                code, obj = gw.handle_region_status(token)
            elif path == "/sl/world/terrain":
                code, obj = gw.handle_world_terrain(token, qparams)
            elif path == "/sl/mesh":
                code, obj = gw.handle_mesh(token, qparams)
            elif path == "/sl/money/balance":
                code, obj = gw.handle_money_balance(token, qparams)
            elif path == "/sl/pay/price":
                code, obj = gw.handle_pay_price(token, qparams)
            elif path == "/sl/inventory/tree":
                code, obj = gw.handle_inventory_tree(token)
            elif path == "/sl/inventory/folder":
                code, obj = gw.handle_inventory_folder(token, qparams)
            elif path == "/sl/social/friends":
                code, obj = gw.handle_social_friends(token)
            elif path == "/sl/media/parcel":
                code, obj = gw.handle_media_parcel(token, qparams)
            else:
                code, obj = gw.handle_world_snapshot(token, qparams)
            self._send_json(code, obj)
            return
        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        gw: LoginGateway = self.server.gateway  # type: ignore[attr-defined]
        if path not in ("/sl/login", "/sl/logout", "/sl/enter", "/sl/chat", "/sl/control", "/sl/touch", "/sl/sit", "/sl/teleport", "/sl/teleport/lure", "/sl/teleport/slurl", "/sl/teleport/home", "/sl/pay/prepare", "/sl/pay", "/sl/dialog/reply", "/sl/im"):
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
        elif path == "/sl/chat":
            code, obj = gw.handle_chat(payload)
        elif path == "/sl/control":
            code, obj = gw.handle_control(payload)
        elif path == "/sl/touch":
            code, obj = gw.handle_touch(payload)
        elif path == "/sl/sit":
            code, obj = gw.handle_sit(payload)
        elif path == "/sl/teleport":
            code, obj = gw.handle_teleport(payload)
        elif path == "/sl/teleport/lure":
            code, obj = gw.handle_teleport_lure(payload)
        elif path == "/sl/teleport/slurl":
            code, obj = gw.handle_teleport_slurl(payload)
        elif path == "/sl/teleport/home":
            code, obj = gw.handle_teleport_home(payload)
        elif path == "/sl/pay/prepare":
            code, obj = gw.handle_pay_prepare(payload)
        elif path == "/sl/pay":
            code, obj = gw.handle_pay_confirm(payload)
        elif path == "/sl/dialog/reply":
            code, obj = gw.handle_dialog_reply(payload)
        elif path == "/sl/im":
            code, obj = gw.handle_im(payload)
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
