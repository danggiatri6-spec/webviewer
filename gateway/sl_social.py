"""Second Life social friends list & GetDisplayNames CAPS client.

Combines:
  - `buddy-list` from login.cgi (UUID + rights_given / rights_has)
  - Live `OnlineNotification` / `OfflineNotification` UDP updates
  - `GetDisplayNames` CAPS resolution (batched, cached, secret-free)
"""
from __future__ import annotations

import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable

from . import llsd

MAX_DISPLAY_NAMES_BYTES = 1 * 1024 * 1024
MAX_BATCH_IDS = 50


def _norm_uuid(val: Any) -> str:
    if isinstance(val, uuid.UUID):
        return str(val)
    s = str(val or "").strip()
    if not s:
        return ""
    try:
        return str(uuid.UUID(s))
    except ValueError:
        return ""


def _default_dn_get(url: str, timeout: float) -> tuple[int, bytes]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" and not (parsed.scheme == "http" and (parsed.hostname or "") in ("127.0.0.1", "localhost", "::1")):
        raise ValueError("refusing insecure GetDisplayNames URL")
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Accept": "application/llsd+xml",
            "User-Agent": "InRealm WebViewer/0.1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(MAX_DISPLAY_NAMES_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


class SlDisplayNameResolver:
    """Cached GetDisplayNames CAPS client (stdlib only)."""

    def __init__(
        self,
        cap_url: str,
        *,
        http_get: Callable[[str, float], tuple[int, bytes]] | None = None,
        cache_ttl: float = 300.0,
        timeout: float = 10.0,
    ) -> None:
        self._cap_url = str(cap_url or "")
        self._http_get = http_get or _default_dn_get
        self._cache_ttl = float(cache_ttl)
        self._timeout = float(timeout)
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[float, dict[str, str]]] = {}

    @property
    def available(self) -> bool:
        return bool(self._cap_url)

    def resolve(self, agent_ids: list[str]) -> dict[str, dict[str, str]]:
        clean_ids: list[str] = []
        seen: set[str] = set()
        for raw in agent_ids:
            uid = _norm_uuid(raw)
            if uid and uid not in seen:
                seen.add(uid)
                clean_ids.append(uid)

        now = time.monotonic()
        out: dict[str, dict[str, str]] = {}
        missing: list[str] = []
        with self._lock:
            for uid in clean_ids:
                hit = self._cache.get(uid)
                if hit and (now - hit[0] < self._cache_ttl):
                    out[uid] = dict(hit[1])
                else:
                    missing.append(uid)

        if not missing or not self._cap_url:
            return out

        for i in range(0, len(missing), MAX_BATCH_IDS):
            chunk = missing[i:i + MAX_BATCH_IDS]
            qs = "&".join(f"ids={urllib.parse.quote(uid)}" for uid in chunk)
            sep = "&" if "?" in self._cap_url else "?"
            url = f"{self._cap_url}{sep}{qs}"
            try:
                status, raw = self._http_get(url, self._timeout)
            except Exception:
                continue
            if status != 200 or not raw or len(raw) > MAX_DISPLAY_NAMES_BYTES:
                continue
            try:
                parsed = llsd.loads(raw)
            except Exception:
                continue
            agents = parsed.get("agents") if isinstance(parsed, dict) else None
            if not isinstance(agents, list):
                continue
            with self._lock:
                for ag in agents:
                    if not isinstance(ag, dict):
                        continue
                    uid = _norm_uuid(ag.get("id"))
                    if not uid:
                        continue
                    display_name = str(ag.get("display_name") or "").strip()
                    username = str(ag.get("username") or "").strip()
                    first = str(ag.get("legacy_first_name") or "").strip()
                    last = str(ag.get("legacy_last_name") or "").strip()
                    legacy = f"{first} {last}".strip() if last and last != "Resident" else first
                    entry = {
                        "displayName": display_name or legacy or username or uid[:8],
                        "username": username or legacy or uid[:8],
                        "legacyName": legacy or username or uid[:8],
                    }
                    self._cache[uid] = (now, entry)
                    out[uid] = dict(entry)
        return out


def build_friends_snapshot(
    buddy_list: list[Any] | None,
    online_ids: set[str],
    display_names: dict[str, dict[str, str]] | None = None,
    recent_im_count: int = 0,
) -> dict[str, Any]:
    """Produce a secret-free SL friends list enriched with live online status."""
    dn_map = display_names or {}
    friends: list[dict[str, Any]] = []
    seen: set[str] = set()
    if isinstance(buddy_list, list):
        for raw in buddy_list:
            if not isinstance(raw, dict):
                continue
            bid = _norm_uuid(raw.get("buddy_id"))
            if not bid or bid in seen:
                continue
            seen.add(bid)
            dn = dn_map.get(bid, {})
            friends.append({
                "id": bid,
                "name": dn.get("displayName") or f"Resident {bid[:8]}",
                "username": dn.get("username") or bid[:8],
                "online": bid in online_ids,
                "rightsGiven": int(raw.get("buddy_rights_given") or 0),
                "rightsHas": int(raw.get("buddy_rights_has") or 0),
            })
    friends.sort(key=lambda f: (not f["online"], f["name"].casefold()))
    return {
        "total": len(friends),
        "online": sum(1 for f in friends if f["online"]),
        "friends": friends,
        "recentImCount": int(recent_im_count),
        "source": "sl_live",
    }
