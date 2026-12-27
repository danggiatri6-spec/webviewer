"""Second Life login.cgi client (LLSD XML login + redirect/TOS/MFA handling).

Protocol reference: sl-hybrid-viewer `indra/newview/lllogininstance.cpp`
(`constructAuthParams`, `handleLoginFailure`) and
`indra/viewer_components/login/lllogin.cpp` (redirect loop).

Security: this module never logs or persists credentials. Callers must keep
`password`, `token` and `mfa_hash` out of logs/errors/analytics.
"""
from __future__ import annotations

import hashlib
import platform as _platform
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from . import llsd

AGNI_URL = "https://login.agni.lindenlab.com/cgi-bin/login.cgi"
ADITI_URL = "https://login.aditi.lindenlab.com/cgi-bin/login.cgi"
GRID_URLS = {"agni": AGNI_URL, "aditi": ADITI_URL}
GRID_ALIASES = {
    "agni": "agni", "main": "agni", "secondlife": "agni", "second life": "agni",
    "aditi": "aditi", "beta": "aditi", "test": "aditi",
}

DEFAULT_CHANNEL = "InRealm WebViewer"
DEFAULT_VERSION = "7.2.5"
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_REDIRECTS = 6

# Requested options from LLLoginInstance::constructAuthParams (viewer parity).
VIEWER_OPTIONS = [
    "inventory-root", "inventory-skeleton", "inventory-lib-root",
    "inventory-lib-owner", "inventory-skel-lib", "initial-outfit", "gestures",
    "display_names", "event_categories", "event_notifications",
    "classified_categories", "adult_compliant", "buddy-list", "newuser-config",
    "ui-config", "advanced-mode", "max-agent-groups", "map-server-url",
    "voice-config", "tutorial_setting", "login-flags", "global-textures",
]

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class SlLoginError(Exception):
    """Base error. Messages must never contain user credentials."""


class SlLoginTransportError(SlLoginError):
    pass


class SlLoginProtocolError(SlLoginError):
    pass


class SlLoginInputError(SlLoginError):
    pass


@dataclass
class LoginRequest:
    username: str
    password: str = field(repr=False)
    grid: str = "agni"
    start: str = "last"
    token: str = field(default="", repr=False)
    mfa_hash: str = field(default="", repr=False)
    accept_tos: bool = False
    read_critical: bool = False
    channel: str = DEFAULT_CHANNEL
    version: str = DEFAULT_VERSION
    platform: str = "Lin"
    platform_version: str = _platform.release()
    platform_string: str = f"Linux {_platform.machine()}"
    login_url: str | None = None
    timeout: float = 30.0
    http_post: Callable[[str, bytes, float], Any] | None = field(default=None, repr=False)

    def normalize_username(self) -> str:
        return self.username.strip()

    def split_name(self) -> tuple[str, str]:
        """Match LLPanelLogin::getFields: single-word usernames are legacy
        first + 'Resident'; dots/underscores/spaces separate first/last."""
        name = self.username.strip()
        idx = -1
        for sep in (" ", ".", "_"):
            pos = name.find(sep)
            if pos != -1 and (idx == -1 or pos < idx):
                idx = pos
        if idx == -1:
            return name, "Resident"
        first = name[:idx]
        last = name[idx + 1:].strip()
        return first, (last or "Resident")

    def resolve_url(self) -> str:
        if self.login_url:
            url = self.login_url.strip()
        else:
            grid = GRID_ALIASES.get(self.grid.strip().lower())
            if not grid:
                raise SlLoginInputError("unknown grid (use agni / aditi)")
            url = GRID_URLS[grid]
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("https", "http"):
            raise SlLoginInputError("login URL must be http(s)")
        if parsed.scheme == "http" and parsed.hostname not in _LOOPBACK_HOSTS:
            raise SlLoginInputError("insecure login URL only allowed for loopback mock servers")
        if not parsed.hostname:
            raise SlLoginInputError("login URL missing host")
        return url

    def validate(self) -> None:
        if not self.username.strip():
            raise SlLoginInputError("username is required")
        if len(self.password) > 512:
            raise SlLoginInputError("password too long")

    def build_payload(self, method: str = "login_to_simulator") -> dict:
        self.validate()
        first, last = self.split_name()
        # Viewer parity: LLPanelLogin hashes the password with MD5 and sends
        # legacy agent credentials (first/last + "$1$<md5>"); single-word SL
        # usernames get last name "Resident".
        passwd_hash = "$1$" + hashlib.md5(self.password.encode("utf-8")).hexdigest()
        # Hashed device id, never the raw machine name or credentials.
        fingerprint = hashlib.md5(f"inrealm-webviewer:{socket.gethostname()}".encode("utf-8")).hexdigest()
        token = re.sub(r"\s+", "", self.token or "")
        params = {
            "first": first,
            "last": last,
            "passwd": passwd_hash,
            "start": self.start or "last",
            "agree_to_tos": bool(self.accept_tos),
            "read_critical": bool(self.read_critical),
            "last_exec_event": 0,
            "last_exec_duration": 0.0,
            "last_exec_session_id": str(uuid.UUID(int=0)),
            "mac": fingerprint,
            "version": self.version,
            "channel": self.channel,
            "platform": self.platform,
            "address_size": 64,
            "platform_version": self.platform_version,
            "platform_string": self.platform_string,
            "id0": fingerprint[:16],
            "host_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"inrealm-webviewer:{fingerprint}")),
            "extended_errors": True,
            "token": token,
            "mfa_hash": self.mfa_hash or "",
        }
        return {
            "method": method,
            "params": params,
            "options": list(VIEWER_OPTIONS),
            "http_params": {"timeout": self.timeout, "retries": 2, "DNSCacheTimeout": 30.0},
        }


def _default_http_post(url: str, body: bytes, timeout: float) -> dict:
    """POST an LLSD XML request to login.cgi.

    Verified against login.agni.lindenlab.com: the live endpoint accepts the
    flattened login params map directly with Content-Type application/llsd+xml
    (an XML-RPC methodCall wrapper is rejected with HTTP 400). It answers with
    an LLSD XML <map> containing the login struct flat (login / reason / ...).
    """
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/llsd+xml",
            "Accept": "application/llsd+xml",
            "User-Agent": f"{DEFAULT_CHANNEL}/{DEFAULT_VERSION}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise SlLoginTransportError(f"login.cgi HTTP {exc.code}") from None
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        # Do not echo request details; reason only.
        raise SlLoginTransportError(f"login.cgi network error: {type(exc).__name__}") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise SlLoginProtocolError("login.cgi response too large")
    try:
        data = llsd.loads(raw)
    except ValueError as exc:
        raise SlLoginProtocolError(f"login.cgi returned invalid LLSD: {exc}") from None
    if not isinstance(data, dict):
        raise SlLoginProtocolError("login.cgi returned non-map LLSD")
    # Response is normally flat (login/reason/agent_id/...); normalize to the
    # wrapper shape used by the viewer's XMLRPC listener.
    if "responses" not in data and "login" in data:
        return {"status": "Complete", "responses": data}
    return data

def _post_with_retries(post: Callable[[str, bytes, float], Any], url: str, body: bytes, timeout: float) -> dict:
    """One network attempt per URL (viewer retries at LLHTTP layer; keep deterministic here)."""
    data = post(url, body, timeout)
    if not isinstance(data, dict):
        raise SlLoginProtocolError("login response is not an LLSD map")
    return data


def interpret_login_response(response: dict) -> dict:
    """Map a raw login.cgi LLSD response to a safe intermediate result dict.

    Secret session fields stay in the returned dict for the gateway to store
    server-side; callers must project a browser-safe view before sending it out.
    """
    responses = response.get("responses")
    if not isinstance(responses, dict):
        # XML-RPC login.cgi returns the responses struct flat (no wrapper).
        if "login" in response:
            responses = response
        else:
            raise SlLoginProtocolError("login response missing `responses` map")
    login_flag = str(responses.get("login", "")).strip().lower()
    next_url = responses.get("next_url")
    next_method = responses.get("next_method")
    if login_flag == "indeterminate" or (next_url and login_flag not in ("true", "false")):
        return {
            "status": "redirect",
            "next_url": str(next_url or ""),
            "next_method": str(next_method or "login_to_simulator"),
        }
    if login_flag == "true":
        agent_id = responses.get("agent_id")
        return {
            "status": "online",
            "agent_id": str(agent_id) if agent_id is not None else "",
            "session_id": str(responses.get("session_id") or ""),
            "secure_session_id": str(responses.get("secure_session_id") or ""),
            "circuit_code": responses.get("circuit_code"),
            "sim_ip": str(responses.get("sim_ip") or ""),
            "sim_port": responses.get("sim_port"),
            "region_x": responses.get("region_x"),
            "region_y": responses.get("region_y"),
            "region_handle": str(responses.get("region_handle") or ""),
            "look_at": responses.get("look_at"),
            "start_location": str(responses.get("start_location") or ""),
            "agent_region_access": str(responses.get("agent_region_access") or ""),
            "seed_capability": str(responses.get("seed_capability") or ""),
            "display_name": str(responses.get("display_name") or ""),
            "home": responses.get("home") if isinstance(responses.get("home"), dict) else {},
            "inventory_root": responses.get("inventory-root") if isinstance(responses.get("inventory-root"), list) else [],
            "inventory_skeleton": responses.get("inventory-skeleton") if isinstance(responses.get("inventory-skeleton"), list) else [],
            "initial_outfit": responses.get("initial-outfit") if isinstance(responses.get("initial-outfit"), list) else [],
            "buddy_list": responses.get("buddy-list") if isinstance(responses.get("buddy-list"), list) else [],
            "access_token": str(responses.get("access_token") or ""),
            "refresh_token": str(responses.get("refresh_token") or ""),
            "raw_keys": sorted(responses.keys()),
        }
    if login_flag == "false" or login_flag:
        reason = str(responses.get("reason") or "")
        message = str(responses.get("message") or "")
        message_id = str(responses.get("message_id") or "")
        message_args = responses.get("message_args") if isinstance(responses.get("message_args"), dict) else {}
        base = {
            "status": "failed",
            "reason": reason or "unknown",
            "message": message,
            "message_id": message_id,
            "message_args": message_args,
            "login": False,
        }
        if reason == "mfa_challenge":
            base.update({
                "status": "mfa_challenge",
                "mfa_hash": str(responses.get("mfa_hash") or ""),
                "message": message or "需要 MFA 验证码（Authenticator Code）",
            })
        elif reason == "tos":
            base.update({"status": "tos", "message": message or "需要同意 Second Life 服务条款"})
        elif reason == "critical":
            base.update({"status": "critical", "message": message or "需要确认关键公告"})
        elif reason == "update":
            base.update({
                "status": "update",
                "required_version": str(message_args.get("VERSION") or ""),
                "message": message or "当前版本被要求更新",
            })
        elif reason == "key":
            base.update({"message": message or "账号或密码错误"})
        return base
    raise SlLoginProtocolError(f"unexpected login flag: {login_flag!r}")


def login_to_simulator(req: LoginRequest) -> dict:
    """Perform the login handshake, following viewer redirects.

    Returns `interpret_login_response` dict with status one of:
    online / mfa_challenge / tos / critical / update / failed.
    """
    url = req.resolve_url()
    method = "login_to_simulator"
    post = req.http_post or _default_http_post
    for _ in range(MAX_REDIRECTS + 1):
        payload = req.build_payload(method=method)
        # Live login.cgi accepts the flattened params map (including `options`)
        # directly as LLSD XML; no methodCall/method wrapper.
        flat_params = dict(payload["params"])
        flat_params["options"] = payload["options"]
        body = llsd.dumps(flat_params)
        raw = _post_with_retries(post, url, body, req.timeout)
        status = str(raw.get("status") or "Complete").strip()
        if status in ("CURLError", "BadType", "XMLRPCError", "OtherError"):
            raise SlLoginTransportError(f"login transport failed: {status}")
        if status not in ("Complete", "Started", ""):
            raise SlLoginProtocolError(f"unexpected login status: {status}")
        result = interpret_login_response(raw)
        if result.get("status") != "redirect":
            return result
        next_url = result.get("next_url") or ""
        if not next_url:
            raise SlLoginProtocolError("redirect without next_url")
        parsed = urllib.parse.urlsplit(next_url)
        if parsed.scheme not in ("https", "http") or (parsed.scheme == "http" and parsed.hostname not in _LOOPBACK_HOSTS):
            raise SlLoginProtocolError("refusing insecure redirect target")
        url = next_url
        method = result.get("next_method") or "login_to_simulator"
    raise SlLoginProtocolError("too many login redirects")


def public_login_result(result: dict) -> dict:
    """Project a login result into a browser-safe payload (no secrets)."""
    status = result.get("status")
    if status == "online":
        home = result.get("home") if isinstance(result.get("home"), dict) else {}
        look_at = result.get("look_at")
        return {
            "ok": True,
            "status": "online",
            "agentId": result.get("agent_id", ""),
            "displayName": result.get("display_name", ""),
            "region": {
                "x": result.get("region_x"),
                "y": result.get("region_y"),
                # Region name is only known after the UDP RegionHandshake;
                # agent_region_access is a rating code (e.g. "A"/"M"/"G").
                "name": "",
                "access": result.get("agent_region_access", ""),
                "simIp": result.get("sim_ip", ""),
                "simPort": result.get("sim_port"),
            },
            "startLocation": result.get("start_location", ""),
            "lookAt": look_at if isinstance(look_at, str) else "",
            "home": home,
            "circuitCode": result.get("circuit_code"),
            "capabilities": {
                "seedPresent": bool(result.get("seed_capability")),
                "sessionPresent": bool(result.get("session_id") or result.get("secure_session_id")),
            },
        }
    out = {"ok": False, "status": status or "failed"}
    for key in ("reason", "message", "message_id", "required_version", "mfa_hash", "login"):
        if key in result and result[key] not in (None, ""):
            out[key] = result[key]
    return out
