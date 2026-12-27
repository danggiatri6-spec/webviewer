"""Second Life EventQueueGet CAPS long-poll client (stdlib only).

Matches the official Second Life viewer `lleventpolling.cpp`:
  - POSTs LLSD XML map `{"ack": <int|undef>, "done": false}` to the
    `EventQueueGet` capability URL.
  - HTTP 502 is the simulator's normal long-poll idle timeout; retry quietly.
  - Parses returned `{"id": <int>, "events": [{"message": str, "body": dict}]}`
    and dispatches structured events (TeleportFinish, CrossedRegion,
    EstablishAgentCommunication, ChatterBox/IM, etc.).
  - Never logs or exposes the EventQueueGet capability URL.
"""
from __future__ import annotations

import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from . import llsd


def _default_eq_post(url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/llsd+xml",
            "Accept": "application/llsd+xml",
            "User-Agent": "WebViewerSLGateway/0.1",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(2 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def _ip_from_llsd(val: Any) -> str:
    if isinstance(val, (bytes, bytearray)) and len(val) == 4:
        return socket.inet_ntoa(bytes(val))
    if isinstance(val, str) and val.strip():
        return val.strip()
    return ""


def extract_region_handoff(message: str, body: Any) -> dict[str, Any] | None:
    """Extract internal target region endpoint from TeleportFinish / CrossedRegion."""
    if not isinstance(body, dict):
        return None
    if message == "TeleportFinish":
        arr = body.get("Info")
        info = arr[0] if isinstance(arr, list) and arr else {}
        if not isinstance(info, dict):
            return None
        sim_ip = _ip_from_llsd(info.get("SimIP"))
        sim_port = int(info.get("SimPort") or 0)
        seed = str(info.get("SeedCapability") or "")
        handle = int(info.get("RegionHandle") or 0)
        if sim_ip and sim_port > 0 and seed:
            return {"reason": "teleport", "sim_ip": sim_ip, "sim_port": sim_port,
                    "seed_capability": seed, "region_handle": handle}
    elif message == "CrossedRegion":
        arr = body.get("RegionData")
        info = arr[0] if isinstance(arr, list) and arr else {}
        if not isinstance(info, dict):
            return None
        sim_ip = _ip_from_llsd(info.get("SimIP"))
        sim_port = int(info.get("SimPort") or 0)
        seed = str(info.get("SeedCapability") or "")
        handle = int(info.get("RegionHandle") or 0)
        if sim_ip and sim_port > 0 and seed:
            return {"reason": "crossing", "sim_ip": sim_ip, "sim_port": sim_port,
                    "seed_capability": seed, "region_handle": handle}
    return None


def _safe_media_url(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    try:
        parsed = urllib.parse.urlsplit(s)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    return s[:512]


def extract_parcel_properties(body: Any) -> dict[str, Any] | None:
    """Extract safe parcel audio/media metadata from an EventQueueGet ParcelProperties event."""
    if not isinstance(body, dict):
        return None
    pd_list = body.get("ParcelData")
    pd = pd_list[0] if isinstance(pd_list, list) and pd_list and isinstance(pd_list[0], dict) else (
        pd_list if isinstance(pd_list, dict) else None
    )
    if not isinstance(pd, dict):
        return None
    md_list = body.get("MediaData")
    md = md_list[0] if isinstance(md_list, list) and md_list and isinstance(md_list[0], dict) else {}
    return {
        "localId": int(pd.get("LocalID") or 0),
        "name": str(pd.get("Name") or "")[:120],
        "description": str(pd.get("Desc") or "")[:240],
        "musicUrl": _safe_media_url(pd.get("MusicURL")),
        "mediaUrl": _safe_media_url(pd.get("MediaURL")),
        "mediaDesc": str(md.get("MediaDesc") or pd.get("MediaDesc") or "")[:160],
        "mediaType": str(md.get("MediaType") or pd.get("MediaType") or "")[:64],
        "mediaAutoScale": bool(pd.get("MediaAutoScale")),
        "area": int(pd.get("Area") or 0),
        "salePrice": int(pd.get("SalePrice") or 0),
        "parcelFlags": int(pd.get("ParcelFlags") or 0),
        "ownerId": str(pd.get("OwnerID") or ""),
        "updatedAt": round(time.time(), 2),
    }


def summarize_eq_event(message: str, body: Any) -> dict[str, Any]:
    """Produce a safe, secret-free summary of an EventQueueGet event."""
    out: dict[str, Any] = {"message": str(message or "Unknown"), "ts": round(time.time(), 2)}
    if not isinstance(body, dict):
        return out
    if message == "TeleportFinish":
        info_list = body.get("Info")
        info = info_list[0] if isinstance(info_list, list) and info_list else {}
        if isinstance(info, dict):
            out["simPort"] = info.get("SimPort")
            out["regionHandle"] = info.get("RegionHandle")
            out["hasSeedCap"] = bool(info.get("SeedCapability"))
    elif message == "CrossedRegion":
        r_list = body.get("RegionData")
        r = r_list[0] if isinstance(r_list, list) and r_list else {}
        if isinstance(r, dict):
            out["simPort"] = r.get("SimPort")
            out["regionHandle"] = r.get("RegionHandle")
            out["hasSeedCap"] = bool(r.get("SeedCapability"))
    elif message == "EstablishAgentCommunication":
        out["hasSeedCap"] = bool(body.get("seed-capability"))
    elif message in ("ChatterBoxInvitation", "ChatterBoxSessionEventReply"):
        out["sessionName"] = str(body.get("session_name") or "")[:80]
    return out


class SlEventQueueClient:
    """Background EventQueueGet CAPS poller for one live SL region session."""

    def __init__(
        self,
        cap_url: str,
        *,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        on_handoff: Callable[[dict[str, Any]], None] | None = None,
        on_parcel: Callable[[dict[str, Any]], None] | None = None,
        http_post: Callable[[str, bytes, float], tuple[int, bytes]] | None = None,
        poll_timeout: float = 35.0,
    ) -> None:
        self._cap_url = cap_url
        self._on_event = on_event
        self._on_handoff = on_handoff
        self._on_parcel = on_parcel
        self._http_post = http_post or _default_eq_post
        self._poll_timeout = float(poll_timeout)
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self.running = False
        self.ack_id: int | None = None
        self.events_received = 0
        self.polls = 0
        self.last_error = ""
        self.recent_events: list[dict[str, Any]] = []

    def poll_once(self) -> int:
        """Execute one EventQueueGet POST; returns number of events received."""
        payload_map: dict[str, Any] = {"done": False}
        if self.ack_id is not None:
            payload_map["ack"] = self.ack_id
        else:
            payload_map["ack"] = None
        body = llsd.dumps(payload_map)
        status, raw = self._http_post(self._cap_url, body, self._poll_timeout)
        with self._lock:
            self.polls += 1
        if status == 502:
            # Normal SL long-poll timeout when no events arrived
            return 0
        if status == 404 or status == 410:
            with self._lock:
                self.last_error = f"eq_closed_{status}"
            self._stop.set()
            return 0
        if status != 200 or not raw:
            with self._lock:
                self.last_error = f"eq_http_{status}"
            return 0
        parsed = llsd.loads(raw)
        if not isinstance(parsed, dict):
            return 0
        new_ack = parsed.get("id")
        if isinstance(new_ack, int):
            with self._lock:
                self.ack_id = new_ack
        events = parsed.get("events")
        if not isinstance(events, list):
            return 0
        count = 0
        for ev in events:
            if not isinstance(ev, dict):
                continue
            msg = str(ev.get("message") or "")
            ev_body = ev.get("body")
            summary = summarize_eq_event(msg, ev_body)
            with self._lock:
                self.events_received += 1
                self.recent_events.append(summary)
                if len(self.recent_events) > 30:
                    self.recent_events = self.recent_events[-30:]
            if self._on_event:
                try:
                    self._on_event(msg, summary)
                except Exception:
                    pass
            if self._on_handoff and msg in ("TeleportFinish", "CrossedRegion"):
                handoff = extract_region_handoff(msg, ev_body)
                if handoff is not None:
                    try:
                        self._on_handoff(handoff)
                    except Exception:
                        pass
            if self._on_parcel and msg == "ParcelProperties":
                parcel = extract_parcel_properties(ev_body)
                if parcel is not None:
                    try:
                        self._on_parcel(parcel)
                    except Exception:
                        pass
            count += 1
        with self._lock:
            self.last_error = ""
        return count

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self.last_error = type(exc).__name__
                self._stop.wait(0.5)
        with self._lock:
            self.running = False

    def start(self) -> None:
        if not self._cap_url:
            return
        with self._lock:
            if self.running:
                return
            self._stop.clear()
            self.running = True
        self._thread = threading.Thread(target=self._loop, name="sl-event-queue", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._cap_url and self.ack_id is not None:
            try:
                body = llsd.dumps({"ack": self.ack_id, "done": True})
                self._http_post(self._cap_url, body, 2.0)
            except Exception:
                pass
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        self._thread = None
        with self._lock:
            self.running = False

    def public_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "ackId": self.ack_id,
                "polls": self.polls,
                "eventsReceived": self.events_received,
                "recent": list(self.recent_events[-10:]),
                "lastError": self.last_error,
            }
