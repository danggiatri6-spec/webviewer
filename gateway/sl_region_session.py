"""Owns one live SL region circuit + background UDP pump + CAPS seed data.

The login gateway keeps credentials in memory; this object attaches the UDP
circuit and exposes only safe status (region name/position/packet counters,
capability *names* — never capability URLs which contain session secrets).
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from .sl_caps import DEFAULT_CAPABILITIES, SlCapsError, public_caps_summary, request_seed_capabilities
from .sl_region import SlRegionClient


class RegionSession:
    def __init__(self, record: dict[str, Any], *,
                 client_factory: Callable[..., Any] | None = None,
                 caps_fetcher: Callable[..., dict[str, str]] | None = None,
                 connect_timeout: float = 12.0,
                 caps_timeout: float = 12.0) -> None:
        self.record = record
        factory = client_factory or SlRegionClient
        self.client = factory(record, timeout=0.5, on_event=self._on_event)
        self.caps_fetcher = caps_fetcher or request_seed_capabilities
        self.connect_timeout = connect_timeout
        self.caps_timeout = caps_timeout
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._status = "idle"
        self._last_error = ""
        self.event_counts: dict[str, int] = {}
        self.chats: list[dict[str, Any]] = []
        self.caps_names: list[str] = []
        self.caps_count = 0
        self.caps_error = ""
        self._caps: dict[str, str] = {}

    def _on_event(self, name: str, data: dict[str, Any]) -> None:
        if name == "packet_in":
            return  # counted via state.packets_in; keep event_counts meaningful
        with self._lock:
            self.event_counts[name] = self.event_counts.get(name, 0) + 1
            if name == "chat" and len(self.chats) < 50:
                self.chats.append({
                    "fromName": data.get("from_name", ""),
                    "chatType": data.get("chat_type", 0),
                    "audible": data.get("audible", 0),
                    "position": list(data.get("position") or []),
                    "message": data.get("message", ""),
                })

    def _fetch_caps(self) -> None:
        seed = self.record.get("seed_capability", "")
        if not seed:
            self.caps_error = "seed capability missing"
            return
        try:
            caps = self.caps_fetcher(seed, DEFAULT_CAPABILITIES, timeout=self.caps_timeout)
            if not isinstance(caps, dict):
                raise SlCapsError("CAPS response is not a map")
            with self._lock:
                self._caps = dict(caps)
                summary = public_caps_summary(self._caps)
                self.caps_names = summary["names"]
                self.caps_count = summary["count"]
                self.caps_error = ""
        except Exception as exc:  # noqa: BLE001 - status must stay safe/public
            with self._lock:
                self.caps_error = str(exc) if isinstance(exc, SlCapsError) else type(exc).__name__

    def _pump_loop(self) -> None:
        next_update = time.time() + 1.0
        while not self._stop.is_set():
            try:
                self.client.poll_once(0.1)
                if getattr(self.client.state, "connected", False) and time.time() >= next_update:
                    self.client.send_agent_update()
                    next_update = time.time() + 1.0
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._last_error = type(exc).__name__
                time.sleep(0.05)

    def start(self, timeout: float | None = None) -> dict[str, Any]:
        with self._lock:
            if self._status == "connected":
                return self.public_state()
            self._status = "connecting"
            self._stop.clear()
        deadline = time.time() + (self.connect_timeout if timeout is None else timeout)
        try:
            self.client.start_handshake()
            while time.time() < deadline and not self.client.state.connected:
                if self._stop.is_set():
                    break
                self.client.poll_once(min(0.2, max(0.01, deadline - time.time())))
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._last_error = f"{type(exc).__name__}: {exc}"
        if self.client.state.connected:
            self._fetch_caps()
            with self._lock:
                self._status = "connected"
            self._thread = threading.Thread(target=self._pump_loop, name="sl-region-pump", daemon=True)
            self._thread.start()
        else:
            with self._lock:
                self._status = "failed"
        return self.public_state()

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        self._thread = None
        try:
            self.client.logout(wait=1.0)
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            if self._status != "failed":
                self._status = "stopped"

    def public_state(self) -> dict[str, Any]:
        st = self.client.state
        with self._lock:
            return {
                "ok": True,
                "connected": bool(st.connected),
                "status": self._status,
                "region": {
                    "name": getattr(st, "region_name", "") or "",
                    "id": getattr(st, "region_id", "") or "",
                    "handle": getattr(st, "region_handle", 0) or 0,
                    "x": getattr(self.client, "region_x", None),
                    "y": getattr(self.client, "region_y", None),
                    "simPort": getattr(st, "sim_port", 0) or 0,
                },
                "position": list(getattr(st, "position", []) or []),
                "lookAt": list(getattr(st, "look_at", []) or []),
                "channelVersion": getattr(st, "channel_version", "") or "",
                "circuit": {
                    "acked": bool(getattr(st, "circuit_acked", False)),
                    "handshakeReceived": bool(getattr(st, "handshake_received", False)),
                    "handshakeReplied": bool(getattr(st, "handshake_replied", False)),
                    "movementComplete": bool(getattr(st, "movement_complete", False)),
                },
                "packetsIn": int(getattr(st, "packets_in", 0)),
                "packetsOut": int(getattr(st, "packets_out", 0)),
                "lastPing": getattr(st, "last_ping", None),
                "events": dict(self.event_counts),
                "capabilities": {
                    "names": list(self.caps_names),
                    "count": self.caps_count,
                    "error": self.caps_error,
                },
                "chats": list(self.chats[-20:]),
                "lastError": self._last_error,
            }
