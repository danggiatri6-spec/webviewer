"""Second Life CAPS seed capability client (LLSD XML over HTTPS, stdlib only).

After entering a region the viewer POSTs a JSON-ish LLSD array of capability
names to `seed_capability`:

    POST <seed_capability>
    Content-Type: application/llsd+xml
    Accept: application/llsd+xml
    <llsd><array><string>EventQueueGet</string>...</array></llsd>

The simulator answers with an LLSD map of `{capability_name: url}`. Those URLs
are the HTTP half of the region API (EventQueue, textures, meshes, inventory).
"""
from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import llsd

# Core subset requested by the WebViewer gateway (viewer requests dozens; unknown
# names are simply omitted from the returned map).
DEFAULT_CAPABILITIES = [
    "AgentState",
    "EventQueueGet",
    "GetTexture",
    "GetMesh",
    "GetMesh2",
    "FetchInventory",
    "FetchInventoryDescendents2",
    "FetchLibDescendents2",
    "SimulatorFeatures",
    "AvatarRenderInfo",
    "ViewerStartAuction",
    "GetDisplayNames",
]

MAX_CAPS_BYTES = 2 * 1024 * 1024


class SlCapsError(Exception):
    """CAPS request failure; message never contains the seed URL path token."""


def _is_loopback(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname or ""
    return host in ("127.0.0.1", "localhost", "::1")


def request_seed_capabilities(seed_url: str, names: list[str] | None = None,
                              timeout: float = 15.0) -> dict[str, str]:
    """POST capability names to the seed URL and return `{name: url}`."""
    if not isinstance(seed_url, str) or not seed_url:
        raise SlCapsError("seed capability missing")
    parsed = urllib.parse.urlsplit(seed_url)
    if parsed.scheme != "https" and not (parsed.scheme == "http" and _is_loopback(seed_url)):
        raise SlCapsError("refusing insecure seed capability URL")
    wanted = list(names) if names is not None else list(DEFAULT_CAPABILITIES)
    body = llsd.dumps(wanted)
    req = urllib.request.Request(
        seed_url, data=body, method="POST",
        headers={
            "Content-Type": "application/llsd+xml",
            "Accept": "application/llsd+xml",
            "User-Agent": "InRealm WebViewer/0.1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_CAPS_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise SlCapsError(f"CAPS HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SlCapsError(f"CAPS network error: {type(exc).__name__}") from None
    if len(raw) > MAX_CAPS_BYTES:
        raise SlCapsError("CAPS response too large")
    try:
        data = llsd.loads(raw)
    except ValueError:
        raise SlCapsError("CAPS returned invalid LLSD") from None
    if not isinstance(data, dict):
        raise SlCapsError("CAPS response is not a map")
    out: dict[str, str] = {}
    for key, value in data.items():
        if isinstance(value, str) and value:
            out[str(key)] = value
    return out


def public_caps_summary(caps: dict[str, str]) -> dict[str, Any]:
    """Names + safe hosts only (capability URLs embed per-session secrets)."""
    hosts: dict[str, str] = {}
    for name, url in caps.items():
        try:
            p = urllib.parse.urlsplit(url)
            hosts[name] = p.hostname or ""
        except ValueError:
            hosts[name] = ""
    return {"names": sorted(caps.keys()), "count": len(caps), "hosts": hosts}
