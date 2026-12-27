"""Owns one live SL region circuit + background UDP pump + CAPS seed data.

The login gateway keeps credentials in memory; this object attaches the UDP
circuit and exposes only safe status (region name/position/packet counters,
capability *names* — never capability URLs which contain session secrets).
"""
from __future__ import annotations

import secrets
import threading
import time
import uuid
from typing import Any, Callable

from .sl_caps import DEFAULT_CAPABILITIES, SlCapsError, public_caps_summary, request_seed_capabilities
import math
import urllib.parse
from .sl_region import SlRegionClient
from .sl_event_queue import SlEventQueueClient
from .sl_mesh import SlMeshPipeline
from .sl_terrain import SlTerrainGrid
from .sl_textures import SlTexturePipeline
from .sl_inventory import SlInventoryFetcher, build_inventory_tree
from .sl_social import SlDisplayNameResolver, build_friends_snapshot
from .sl_world import SlWorldState


def parse_slurl(raw: str) -> dict[str, Any]:
    """Parse secondlife://Region/x/y/z, maps.secondlife.com/secondlife/..., or Region/x/y/z."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("empty_slurl")
    rest = text
    low = rest.lower()
    if low.startswith("secondlife://"):
        rest = rest[len("secondlife://"):]
    elif low.startswith("http://") or low.startswith("https://"):
        parsed = urllib.parse.urlsplit(rest)
        path = parsed.path.lstrip("/")
        if path.lower().startswith("secondlife/"):
            rest = path[len("secondlife/"):]
        else:
            raise ValueError("invalid_slurl_url")
    parts = [p for p in rest.split("/") if p != ""]
    if not parts:
        raise ValueError("missing_region_name")
    region = urllib.parse.unquote(parts[0]).strip()
    if not region or len(region) > 63:
        raise ValueError("invalid_region_name")
    try:
        x = float(parts[1]) if len(parts) > 1 else 128.0
        y = float(parts[2]) if len(parts) > 2 else 128.0
        z = float(parts[3]) if len(parts) > 3 else 25.0
    except ValueError:
        raise ValueError("invalid_slurl_coords") from None
    return {
        "region": region,
        "x": max(0.0, min(255.0, x)),
        "y": max(0.0, min(255.0, y)),
        "z": max(0.0, min(4096.0, z)),
    }


class RegionSession:
    def __init__(self, record: dict[str, Any], *,
                 client_factory: Callable[..., Any] | None = None,
                 caps_fetcher: Callable[..., dict[str, str]] | None = None,
                 connect_timeout: float = 12.0,
                 caps_timeout: float = 12.0,
                 texture_pipeline: SlTexturePipeline | None = None,
                 mesh_pipeline: SlMeshPipeline | None = None,
                 eq_http_post: Callable[..., Any] | None = None,
                 enable_event_queue: bool = True,
                 max_pay_amount: int = 10000) -> None:
        self.record = record
        self._client_factory = client_factory or SlRegionClient
        self.client = self._client_factory(record, timeout=0.5, on_event=self._on_event)
        self.handoff_count = 0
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
        self.world = SlWorldState()
        self.terrain = SlTerrainGrid()
        self.textures = texture_pipeline or SlTexturePipeline()
        self.meshes = mesh_pipeline or SlMeshPipeline()
        self._eq_http_post = eq_http_post
        self._enable_event_queue = bool(enable_event_queue)
        self._eq: SlEventQueueClient | None = None
        self.max_pay_amount = max(1, int(max_pay_amount))
        self.money_balance: int | None = None
        self.money_updated_at: float | None = None
        self.money_transactions: list[dict[str, Any]] = []
        self.pay_prices: dict[str, dict[str, Any]] = {}
        self._pending_pay_intents: dict[str, dict[str, Any]] = {}
        self.script_dialogs: list[dict[str, Any]] = []
        self._dialog_seq = 0
        self.im_messages: list[dict[str, Any]] = []
        self.online_friends: set[str] = set()
        self.parcel_properties: dict[str, Any] | None = None
        self._inventory_fetcher: SlInventoryFetcher | None = None
        self._display_name_resolver: SlDisplayNameResolver | None = None
        self._map_regions: dict[str, dict[str, Any]] = {}
        self._map_cv = threading.Condition(self._lock)
        self.alerts: list[dict[str, Any]] = []
        self._alert_seq = 0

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
            elif name == "region_handshake":
                wh = data.get("water_height")
                self.world.set_region_info(water_height=wh)
                if wh is not None:
                    self.terrain.water_height = float(wh)
            elif name == "object_update":
                self.world.apply_object_updates(data)
            elif name == "terse_update":
                self.world.apply_terse_updates(data)
            elif name == "coarse_location":
                self.world.apply_coarse_locations(data)
            elif name == "kill_object":
                self.world.apply_kill_objects(data.get("ids") or [])
            elif name == "layer_data":
                self.world.note_layer_data()
                self.terrain.apply_layer_data(data)
            elif name == "avatar_animation":
                self.world.apply_avatar_animation(data)
            elif name == "avatar_appearance":
                self.world.apply_avatar_appearance(data)
            elif name == "money_balance":
                self.money_balance = int(data.get("balance", 0))
                self.money_updated_at = time.time()
                tx = {
                    "at": round(self.money_updated_at, 3),
                    "success": bool(data.get("success", True)),
                    "balance": self.money_balance,
                    "description": str(data.get("description") or ""),
                }
                if "amount" in data:
                    tx["amount"] = int(data["amount"])
                    tx["itemDescription"] = str(data.get("item_description") or "")
                self.money_transactions.append(tx)
                if len(self.money_transactions) > 20:
                    self.money_transactions = self.money_transactions[-20:]
            elif name == "pay_price":
                oid = str(data.get("object_id") or "").lower()
                if oid:
                    self.pay_prices[oid] = {
                        "objectId": oid,
                        "defaultPrice": int(data.get("default_price", -2)),
                        "buttons": [int(b) for b in (data.get("buttons") or [])],
                        "updatedAt": round(time.time(), 3),
                    }
            elif name == "script_dialog":
                self._dialog_seq += 1
                self.script_dialogs.append({
                    "dialogId": self._dialog_seq,
                    "objectId": str(data.get("object_id") or ""),
                    "objectName": str(data.get("object_name") or ""),
                    "ownerName": f"{data.get('first_name', '')} {data.get('last_name', '')}".strip(),
                    "message": str(data.get("message") or ""),
                    "chatChannel": int(data.get("chat_channel", 0)),
                    "buttons": [str(b) for b in (data.get("buttons") or [])],
                    "at": round(time.time(), 3),
                })
                if len(self.script_dialogs) > 10:
                    self.script_dialogs = self.script_dialogs[-10:]
            elif name == "im":
                dlg = int(data.get("dialog", 0))
                if dlg not in (19, 20):  # skip typing start/stop noise
                    self.im_messages.append({
                        "fromAgentId": str(data.get("from_agent_id") or ""),
                        "fromName": str(data.get("from_name") or ""),
                        "message": str(data.get("message") or ""),
                        "dialog": dlg,
                        "imSessionId": str(data.get("im_session_id") or ""),
                        "at": round(time.time(), 3),
                    })
                    if len(self.im_messages) > 40:
                        self.im_messages = self.im_messages[-40:]
            elif name == "online_notification":
                for aid in (data.get("agent_ids") or []):
                    if aid:
                        self.online_friends.add(str(aid).lower())
            elif name == "offline_notification":
                for aid in (data.get("agent_ids") or []):
                    if aid:
                        self.online_friends.discard(str(aid).lower())
            elif name == "map_block":
                for reg in (data.get("regions") or []):
                    rname = str(reg.get("name") or "").strip().lower()
                    if rname and reg.get("handle"):
                        self._map_regions[rname] = dict(reg)
                self._map_cv.notify_all()
            elif name == "alert_message":
                msg = str(data.get("message") or "").strip()
                if msg:
                    self._alert_seq += 1
                    self.alerts.append({"alertId": self._alert_seq, "kind": "alert", "message": msg[:300], "at": round(time.time(), 3)})
                    if len(self.alerts) > 20:
                        self.alerts = self.alerts[-20:]
            elif name == "teleport_progress":
                msg = str(data.get("message") or "").strip()
                if msg:
                    self._alert_seq += 1
                    self.alerts.append({"alertId": self._alert_seq, "kind": "tp_progress", "message": msg[:300], "at": round(time.time(), 3)})
                    if len(self.alerts) > 20:
                        self.alerts = self.alerts[-20:]
            elif name == "teleport_failed":
                reason = str(data.get("reason") or "Teleport failed").strip()
                self._alert_seq += 1
                self.alerts.append({"alertId": self._alert_seq, "kind": "tp_failed", "message": reason[:300], "at": round(time.time(), 3)})
                if len(self.alerts) > 20:
                    self.alerts = self.alerts[-20:]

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
            eq_url = self._caps.get("EventQueueGet", "")
            inv_cap = self._caps.get("FetchInventoryDescendents2", "")
            if inv_cap:
                self._inventory_fetcher = SlInventoryFetcher(inv_cap, str(self.record.get("agent_id") or ""))
            dn_cap = self._caps.get("GetDisplayNames", "")
            if dn_cap:
                self._display_name_resolver = SlDisplayNameResolver(dn_cap)
            if self._enable_event_queue and eq_url and self._eq is None:
                self._eq = SlEventQueueClient(
                    eq_url,
                    on_event=lambda msg, summary: self._on_event(f"eq:{msg}", summary),
                    on_handoff=self._schedule_handoff,
                    on_parcel=self._on_parcel_properties,
                    http_post=self._eq_http_post,
                )
                self._eq.start()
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
                    moving = bool(getattr(self.client.state, "control_flags", 0))
                    next_update = time.time() + (0.1 if moving else 1.0)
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
            if hasattr(self.client, "request_money_balance"):
                try:
                    self.client.request_money_balance()
                except Exception:  # noqa: BLE001
                    pass
            if hasattr(self.client, "send_parcel_properties_request"):
                try:
                    pos = getattr(self.client.state, "position", (128.0, 128.0, 25.0)) or (128.0, 128.0, 25.0)
                    self.client.send_parcel_properties_request(float(pos[0]), float(pos[1]))
                except Exception:  # noqa: BLE001
                    pass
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
        if self._eq is not None:
            try:
                self._eq.stop()
            except Exception:
                pass
            self._eq = None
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
                "world": {
                    **self.world.stats(),
                    "terrainPatches": len(self.terrain.decoded_patches),
                    "textureCache": self.textures.stats(),
                },
                "handoffCount": self.handoff_count,
                "moneyBalance": self.money_balance,
                "dialogs": list(self.script_dialogs[-5:]),
                "ims": list(self.im_messages[-20:]),
                "parcel": dict(self.parcel_properties) if self.parcel_properties else None,
                "alerts": list(self.alerts[-10:]),
                "eventQueue": self._eq.public_state() if self._eq is not None else {"running": False, "eventsReceived": 0, "recent": []},
                "lastError": self._last_error,
            }

    def world_snapshot(self, *, max_objects: int = 200, max_distance: float = 96.0,
                       adblock: bool = True) -> dict[str, Any]:
        pos = getattr(self.client.state, "position", (128.0, 128.0, 25.0)) or (128.0, 128.0, 25.0)
        snap = self.world.snapshot(
            (float(pos[0]), float(pos[1]), float(pos[2])),
            max_objects=max_objects,
            max_distance=max_distance,
            adblock=adblock,
        )
        snap["position"] = [round(float(pos[0]), 3), round(float(pos[1]), 3), round(float(pos[2]), 3)]
        snap["regionName"] = getattr(self.client.state, "region_name", "") or ""
        return snap

    def send_chat(self, message: str, *, chat_type: int = 1, channel: int = 0) -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        seq = self.client.send_chat(message, chat_type=chat_type, channel=channel)
        return {"ok": True, "seq": seq, "channel": int(channel), "chatType": int(chat_type)}

    def set_control(self, control_flags: int = 0, *,
                    yaw: float | None = None, pitch: float | None = None) -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        look_at = None
        body_rot = None
        if yaw is not None:
            p_val = float(pitch or 0.0)
            y_val = float(yaw)
            cp = math.cos(p_val)
            look_at = (math.cos(y_val) * cp, math.sin(y_val) * cp, math.sin(p_val))
            half = y_val * 0.5
            body_rot = (0.0, 0.0, math.sin(half), math.cos(half))
        self.client.set_control(int(control_flags), look_at=look_at, body_rotation=body_rot)
        return {"ok": True, "controlFlags": int(control_flags) & 0xFFFFFFFF}

    def terrain_snapshot(self, *, step: int = 4) -> dict[str, Any]:
        snap = self.terrain.snapshot(step=step)
        snap["regionName"] = getattr(self.client.state, "region_name", "") or ""
        return snap

    def fetch_texture_webp(self, texture_id: str, *, tier: str = "P2") -> tuple[bytes, dict[str, str]]:
        with self._lock:
            caps_url = self._caps.get("GetTexture", "")
        return self.textures.fetch_webp(caps_url, texture_id, tier=tier)

    def touch_object(self, local_id: int) -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        s1, s2 = self.client.send_touch(int(local_id))
        return {"ok": True, "localId": int(local_id), "grabSeq": s1, "degrabSeq": s2}

    def sit_or_stand(self, target_id: str | None = None, *, stand: bool = False) -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        if stand or not target_id:
            self.client.send_stand()
            return {"ok": True, "action": "stand"}
        seq = self.client.send_sit(target_id)
        return {"ok": True, "action": "sit", "targetId": target_id, "seq": seq}

    def teleport(self, region_handle: int, position: tuple[float, float, float],
                 look_at: tuple[float, float, float] = (1.0, 0.0, 0.0)) -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        seq = self.client.send_teleport(region_handle, position, look_at)
        return {"ok": True, "regionHandle": int(region_handle), "position": list(position), "seq": seq}

    def fetch_mesh(self, mesh_id: str, *, tier: str = "P2") -> dict[str, Any]:
        with self._lock:
            caps_url = self._caps.get("GetMesh2") or self._caps.get("GetMesh") or ""
        return self.meshes.fetch_mesh(caps_url, mesh_id, tier=tier)

    def _validate_uuid(self, value: str, field_name: str) -> str:
        raw = str(value or "").strip()
        try:
            return str(uuid.UUID(raw))
        except Exception as exc:
            raise ValueError(f"invalid_{field_name}") from exc

    def _prune_pay_intents(self, now: float) -> None:
        expired = [k for k, v in self._pending_pay_intents.items() if now >= v["expires_at"]]
        for k in expired:
            self._pending_pay_intents.pop(k, None)

    def get_money_balance(self, *, refresh: bool = False) -> dict[str, Any]:
        if refresh and getattr(self.client.state, "connected", False) and hasattr(self.client, "request_money_balance"):
            self.client.request_money_balance()
        with self._lock:
            return {
                "ok": True,
                "balance": self.money_balance,
                "updatedAt": round(self.money_updated_at, 3) if self.money_updated_at else None,
                "maxPayAmount": self.max_pay_amount,
                "transactions": list(self.money_transactions[-10:]),
            }

    def get_pay_price(self, object_id: str, *, refresh: bool = False) -> dict[str, Any]:
        oid = self._validate_uuid(object_id, "object_id")
        with self._lock:
            cached = self.pay_prices.get(oid)
        if (cached is None or refresh) and getattr(self.client.state, "connected", False):
            if hasattr(self.client, "request_pay_price"):
                self.client.request_pay_price(oid)
        with self._lock:
            cached = self.pay_prices.get(oid)
        if cached is not None:
            default_buttons = [1, 5, 10, 20]
            presets: list[int] = []
            for idx, val in enumerate(cached["buttons"][:4]):
                if val == -1:
                    continue
                if val == -2:
                    presets.append(default_buttons[idx])
                elif val > 0:
                    presets.append(val)
            return {
                "ok": True,
                "ready": True,
                "objectId": oid,
                "defaultPrice": cached["defaultPrice"],
                "allowCustom": cached["defaultPrice"] != -1,
                "buttons": list(cached["buttons"]),
                "presets": presets or default_buttons,
            }
        return {
            "ok": True,
            "ready": False,
            "objectId": oid,
            "defaultPrice": -2,
            "allowCustom": True,
            "buttons": [-2, -2, -2, -2],
            "presets": [1, 5, 10, 20],
        }

    def prepare_pay(self, dest_id: str, amount: int, *, is_object: bool = True,
                    description: str = "", ttl_seconds: float = 60.0) -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        did = self._validate_uuid(dest_id, "dest_id")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
            raise ValueError("invalid_amount")
        if amount > self.max_pay_amount:
            raise ValueError("amount_exceeds_limit")
        now = time.time()
        with self._lock:
            self._prune_pay_intents(now)
            if self.money_balance is not None and amount > self.money_balance:
                raise ValueError("insufficient_balance")
            confirm_token = secrets.token_urlsafe(18)
            self._pending_pay_intents[confirm_token] = {
                "dest_id": did,
                "amount": amount,
                "is_object": bool(is_object),
                "description": str(description or "")[:120],
                "expires_at": now + max(5.0, float(ttl_seconds)),
            }
            bal = self.money_balance
        return {
            "ok": True,
            "confirmToken": confirm_token,
            "expiresIn": int(max(5.0, float(ttl_seconds))),
            "destId": did,
            "amount": amount,
            "isObject": bool(is_object),
            "balance": bal,
            "maxPayAmount": self.max_pay_amount,
        }

    def confirm_pay(self, confirm_token: str, dest_id: str, amount: int, *,
                    is_object: bool = True, description: str = "") -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        tok = str(confirm_token or "").strip()
        if not tok:
            raise ValueError("confirm_token_required")
        did = self._validate_uuid(dest_id, "dest_id")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
            raise ValueError("invalid_amount")
        now = time.time()
        with self._lock:
            self._prune_pay_intents(now)
            intent = self._pending_pay_intents.pop(tok, None)
            if intent is None:
                raise ValueError("invalid_or_expired_confirm_token")
            if (intent["dest_id"] != did or intent["amount"] != amount
                    or intent["is_object"] != bool(is_object)):
                raise ValueError("pay_intent_mismatch")
            if self.money_balance is not None and amount > self.money_balance:
                raise ValueError("insufficient_balance")
            desc = str(description or intent["description"] or "")[:120]
        seq = self.client.send_money_transfer(did, amount, is_object=bool(is_object), description=desc)
        return {
            "ok": True,
            "seq": seq,
            "destId": did,
            "amount": amount,
            "isObject": bool(is_object),
        }

    def reply_script_dialog(self, object_id: str, chat_channel: int,
                            button_index: int, button_label: str,
                            dialog_id: int | None = None) -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        oid = self._validate_uuid(object_id, "object_id")
        seq = self.client.send_script_dialog_reply(oid, int(chat_channel), int(button_index), str(button_label or ""))
        with self._lock:
            if dialog_id is not None:
                self.script_dialogs = [d for d in self.script_dialogs if d["dialogId"] != int(dialog_id)]
            else:
                self.script_dialogs = [d for d in self.script_dialogs if not (d["objectId"] == oid and d["chatChannel"] == int(chat_channel))]
        return {"ok": True, "seq": seq, "objectId": oid, "buttonLabel": str(button_label or "")}

    def send_im(self, to_agent_id: str, message: str, *,
                im_session_id: str | None = None, dialog: int = 0) -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        tid = self._validate_uuid(to_agent_id, "to_agent_id")
        msg = str(message or "").strip()
        if not msg:
            raise ValueError("empty_message")
        sid = self._validate_uuid(im_session_id, "im_session_id") if im_session_id else None
        from_name = str(self.record.get("display_name") or "")
        seq = self.client.send_im(tid, msg, from_name=from_name, im_session_id=sid, dialog=int(dialog))
        return {"ok": True, "seq": seq, "toAgentId": tid}

    def _on_parcel_properties(self, parcel: dict[str, Any]) -> None:
        with self._lock:
            self.parcel_properties = dict(parcel)

    def get_inventory_tree(self) -> dict[str, Any]:
        tree = build_inventory_tree(
            self.record.get("inventory_root"),
            self.record.get("inventory_skeleton"),
        )
        with self._lock:
            caps_avail = bool(self._inventory_fetcher and self._inventory_fetcher.available)
        tree["capsAvailable"] = caps_avail
        tree["ok"] = True
        tree["source"] = "sl_live"
        return tree

    def get_inventory_folder(self, folder_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
        fid = self._validate_uuid(folder_id, "folder_id")
        with self._lock:
            fetcher = self._inventory_fetcher
        if fetcher and fetcher.available:
            res = fetcher.fetch_folder(fid, force_refresh=force_refresh)
            res["ok"] = True
            return res
        # Fallback: return direct subfolders from login inventory-skeleton if CAPS unavailable
        tree = build_inventory_tree(
            self.record.get("inventory_root"),
            self.record.get("inventory_skeleton"),
        )
        subfolders = [f for f in tree["folders"] if f.get("parentId") == fid]
        return {
            "ok": True,
            "folderId": fid,
            "folders": subfolders,
            "items": [],
            "descendents": len(subfolders),
            "source": "sl_skeleton_only",
        }

    def get_social_friends(self) -> dict[str, Any]:
        buddies = self.record.get("buddy_list") or []
        with self._lock:
            online_copy = set(self.online_friends)
            resolver = self._display_name_resolver
            im_count = len(self.im_messages)
        dn_map: dict[str, dict[str, str]] = {}
        if resolver and resolver.available and isinstance(buddies, list):
            ids = [str(b.get("buddy_id") or "") for b in buddies if isinstance(b, dict)]
            if ids:
                dn_map = resolver.resolve(ids)
        snap = build_friends_snapshot(buddies, online_copy, dn_map, recent_im_count=im_count)
        snap["ok"] = True
        return snap

    def get_parcel_media(self, *, refresh: bool = False) -> dict[str, Any]:
        if refresh and getattr(self.client.state, "connected", False) and hasattr(self.client, "send_parcel_properties_request"):
            try:
                pos = getattr(self.client.state, "position", (128.0, 128.0, 25.0)) or (128.0, 128.0, 25.0)
                self.client.send_parcel_properties_request(float(pos[0]), float(pos[1]))
            except Exception:
                pass
        with self._lock:
            parcel = dict(self.parcel_properties) if self.parcel_properties else None
        region_name = getattr(self.client.state, "region_name", "") or ""
        return {
            "ok": True,
            "regionName": region_name,
            "parcel": parcel,
            "hasAudio": bool(parcel and parcel.get("musicUrl")),
            "hasMedia": bool(parcel and parcel.get("mediaUrl")),
            "source": "sl_live",
        }

    def teleport_home(self) -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        seq = self.client.send_teleport_home()
        return {"ok": True, "seq": seq, "destination": "home"}

    def accept_teleport_lure(self, lure_id: str) -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        lid = self._validate_uuid(lure_id, "lure_id")
        seq = self.client.send_teleport_lure_accept(lid)
        return {"ok": True, "seq": seq, "lureId": lid}

    def resolve_region_handle(self, region_name: str, *, timeout: float = 4.0) -> dict[str, Any] | None:
        key = str(region_name or "").strip().lower()
        if not key:
            return None
        cur_name = str(getattr(self.client.state, "region_name", "") or "").strip().lower()
        cur_handle = int(getattr(self.client.state, "region_handle", 0) or 0)
        if cur_name and key == cur_name and cur_handle:
            return {"name": getattr(self.client.state, "region_name", ""), "handle": cur_handle}
        with self._lock:
            if key in self._map_regions:
                return dict(self._map_regions[key])
        if getattr(self.client.state, "connected", False) and hasattr(self.client, "send_map_name_request"):
            self.client.send_map_name_request(region_name)
        deadline = time.time() + max(0.1, float(timeout))
        with self._map_cv:
            while key not in self._map_regions:
                rem = deadline - time.time()
                if rem <= 0:
                    break
                self._map_cv.wait(timeout=rem)
            hit = self._map_regions.get(key)
            return dict(hit) if hit else None

    def teleport_slurl(self, slurl: str, *, resolve_timeout: float = 4.0) -> dict[str, Any]:
        if not getattr(self.client.state, "connected", False):
            raise RuntimeError("not_connected")
        parsed = parse_slurl(slurl)
        resolved = self.resolve_region_handle(parsed["region"], timeout=resolve_timeout)
        if not resolved or not resolved.get("handle"):
            raise LookupError("region_not_found")
        handle = int(resolved["handle"])
        pos = (parsed["x"], parsed["y"], parsed["z"])
        seq = self.client.send_teleport(handle, pos)
        return {
            "ok": True,
            "seq": seq,
            "region": resolved.get("name") or parsed["region"],
            "regionHandle": handle,
            "position": list(pos),
        }

    def _schedule_handoff(self, target: dict[str, Any]) -> None:
        threading.Thread(
            target=self.handoff_to_region,
            args=(target["sim_ip"], target["sim_port"], target["seed_capability"]),
            kwargs={"region_handle": target.get("region_handle", 0)},
            name="sl-region-handoff",
            daemon=True,
        ).start()

    def handoff_to_region(self, sim_ip: str, sim_port: int, seed_capability: str, *,
                          region_handle: int = 0, timeout: float | None = None) -> dict[str, Any]:
        """Switch live UDP circuit + CAPS + EventQueueGet to a new simulator after Teleport/Crossing."""
        # Stop old pump & event queue without logging out of Second Life!
        self._stop.set()
        if self._eq is not None:
            try:
                self._eq.stop()
            except Exception:
                pass
            self._eq = None
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._thread = None
        try:
            self.client.close()
        except Exception:
            pass

        with self._lock:
            self.record["sim_ip"] = sim_ip
            self.record["sim_port"] = int(sim_port)
            self.record["seed_capability"] = seed_capability
            if region_handle:
                self.record["region_handle"] = region_handle
            self.world = SlWorldState()
            self.terrain = SlTerrainGrid()
            self._caps = {}
            self.caps_names = []
            self.caps_count = 0
            self.client = self._client_factory(self.record, timeout=0.5, on_event=self._on_event)
            self._status = "idle"
            self.handoff_count += 1
        return self.start(timeout=timeout)
