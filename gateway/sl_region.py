"""Minimal Second Life region UDP circuit client (stdlib only).

Implements the login → simulator handshake sequence from sl-hybrid-viewer
`llstartup.cpp` / `llviewerregion.cpp`:

  1. UseCircuitCode (reliable)            viewer -> sim
  2. RegionHandshake (zerocoded)          sim -> viewer
  3. RegionHandshakeReply (reliable)      viewer -> sim
  4. CompleteAgentMovement (reliable)     viewer -> sim
  5. AgentMovementComplete                sim -> viewer
  6. AgentUpdate / StartPingCheck loop    both ways

This is intentionally a protocol-level client for the gateway: it proves the
account is actually present in a region and exposes region/position/event data
for the next stage (terrain/objects/CAPS assets → browser renderer).
"""
from __future__ import annotations

import hashlib
import socket
import struct
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

ZERO_CODE_FLAG = 0x80
RELIABLE_FLAG = 0x40
RESENT_FLAG = 0x20
ACK_FLAG = 0x10

# Message IDs (frequency + number from scripts/messages/message_template.msg)
MSG_START_PING_CHECK = (0x01,)                 # High 1
MSG_COMPLETE_PING_CHECK = (0x02,)                # High 2
MSG_AGENT_UPDATE = (0x04,)                       # High 4
MSG_PACKET_ACK = (0xFF, 0xFF, 0xFF, 0xFB)        # Fixed 0xFFFFFFFB
MSG_USE_CIRCUIT_CODE = (0xFF, 0xFF, 0x00, 0x03)  # Low 3
MSG_REGION_HANDSHAKE = (0xFF, 0xFF, 0x00, 0x94)  # Low 148
MSG_REGION_HANDSHAKE_REPLY = (0xFF, 0xFF, 0x00, 0x95)  # Low 149
MSG_COMPLETE_AGENT_MOVEMENT = (0xFF, 0xFF, 0x00, 0xF9)  # Low 249
MSG_AGENT_MOVEMENT_COMPLETE = (0xFF, 0xFF, 0x00, 0xFA)  # Low 250
MSG_LOGOUT_REQUEST = (0xFF, 0xFF, 0x00, 0xFC)    # Low 252
MSG_LOGOUT_REPLY = (0xFF, 0xFF, 0x00, 0xFD)      # Low 253
MSG_CHAT_FROM_SIMULATOR = (0xFF, 0xFF, 0x00, 0x8B)  # Low 139
MSG_COARSE_LOCATION_UPDATE = (0xFF, 0x06)        # Medium 6
MSG_OBJECT_UPDATE = (0x0C,)                      # High 12
MSG_IMPROVED_TERSE_UPDATE = (0x0F,)               # High 15
MSG_KILL_OBJECT = (0x10,)                        # High 16
MSG_OBJECT_UPDATE_COMPRESSED = (0x0D,)           # High 13

NAME_BY_ID = {
    MSG_START_PING_CHECK: "StartPingCheck",
    MSG_COMPLETE_PING_CHECK: "CompletePingCheck",
    MSG_AGENT_UPDATE: "AgentUpdate",
    MSG_PACKET_ACK: "PacketAck",
    MSG_USE_CIRCUIT_CODE: "UseCircuitCode",
    MSG_REGION_HANDSHAKE: "RegionHandshake",
    MSG_REGION_HANDSHAKE_REPLY: "RegionHandshakeReply",
    MSG_COMPLETE_AGENT_MOVEMENT: "CompleteAgentMovement",
    MSG_AGENT_MOVEMENT_COMPLETE: "AgentMovementComplete",
    MSG_LOGOUT_REQUEST: "LogoutRequest",
    MSG_LOGOUT_REPLY: "LogoutReply",
    MSG_CHAT_FROM_SIMULATOR: "ChatFromSimulator",
    MSG_COARSE_LOCATION_UPDATE: "CoarseLocationUpdate",
    MSG_OBJECT_UPDATE: "ObjectUpdate",
    MSG_IMPROVED_TERSE_UPDATE: "ImprovedTerseObjectUpdate",
    MSG_KILL_OBJECT: "KillObject",
    MSG_OBJECT_UPDATE_COMPRESSED: "ObjectUpdateCompressed",
}


# ---- zerocoding (battle-tested format from llzerocode.h) ----
def zerocode_encode(body: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(body)
    while i < n:
        if body[i] == 0:
            j = i
            while j < n and body[j] == 0:
                j += 1
            run = j - i
            while run > 0:
                chunk = min(run, 255)
                out.append(0)
                out.append(chunk)
                run -= chunk
            i = j
        else:
            out.append(body[i])
            i += 1
    return bytes(out)


def zerocode_decode(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        i += 1
        if b != 0:
            out.append(b)
            continue
        out.append(0)
        # continuation zero bytes: each contributes 256 zeros (1 + 255)
        while i < n and data[i] == 0:
            i += 1
            out.extend(b"\x00" * 255)
        if i >= n:
            break
        count = data[i]
        i += 1
        if count > 1:
            out.extend(b"\x00" * (count - 1))
    return bytes(out)


def _uuid_bytes(value: str | bytes | uuid.UUID) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        if len(value) != 16:
            raise ValueError("UUID must be 16 bytes")
        return bytes(value)
    return uuid.UUID(str(value)).bytes


def _uuid_str(raw: bytes) -> str:
    return str(uuid.UUID(bytes=raw))


def pack_uuid(value: str | uuid.UUID) -> bytes:
    return _uuid_bytes(value)


class WireReader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def remaining(self) -> int:
        return len(self.data) - self.pos

    def take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise ValueError(f"wire read past end: need {n} at {self.pos}/{len(self.data)}")
        out = self.data[self.pos:self.pos + n]
        self.pos += n
        return out

    def u8(self) -> int:
        return self.take(1)[0]

    # IMPORTANT: SL template message fields are little-endian on the wire
    # (viewer uses htolememcpy for all fixed numeric fields; the UDP header
    # packet id and ACK-tail ids are the big-endian exceptions).
    def u16(self) -> int:
        return struct.unpack("<H", self.take(2))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def s32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.take(8))[0]

    def f32(self) -> float:
        return struct.unpack("<f", self.take(4))[0]

    def vec3(self) -> tuple[float, float, float]:
        return (self.f32(), self.f32(), self.f32())

    def quat(self) -> tuple[float, float, float, float]:
        return (self.f32(), self.f32(), self.f32(), self.f32())

    def uuid(self) -> str:
        return _uuid_str(self.take(16))

    def var1(self) -> bytes:
        n = self.u8()
        return self.take(n)

    def var2(self) -> bytes:
        n = self.u16()
        return self.take(n)

    def string1(self) -> str:
        # SL variable strings are often NUL padded on the wire.
        return self.var1().decode("utf-8", errors="replace").rstrip("\x00")

    def string2(self) -> str:
        return self.var2().decode("utf-8", errors="replace").rstrip("\x00")


class WireWriter:
    def __init__(self) -> None:
        self.parts: list[bytes] = []

    def u8(self, v: int) -> "WireWriter":
        self.parts.append(bytes([v & 0xFF]))
        return self

    def u32(self, v: int) -> "WireWriter":
        self.parts.append(struct.pack("<I", v & 0xFFFFFFFF))
        return self

    def u64(self, v: int) -> "WireWriter":
        self.parts.append(struct.pack("<Q", v & 0xFFFFFFFFFFFFFFFF))
        return self

    def f32(self, v: float) -> "WireWriter":
        self.parts.append(struct.pack("<f", float(v)))
        return self

    def vec3(self, v: tuple[float, float, float]) -> "WireWriter":
        self.parts.append(struct.pack("<3f", *[float(x) for x in v]))
        return self

    def uuid(self, v: str | uuid.UUID) -> "WireWriter":
        self.parts.append(_uuid_bytes(v))
        return self

    def raw(self, data: bytes) -> "WireWriter":
        self.parts.append(bytes(data))
        return self

    def var1(self, data: bytes) -> "WireWriter":
        if len(data) > 255:
            raise ValueError("Variable 1 field too long")
        self.parts.append(bytes([len(data)]))
        self.parts.append(bytes(data))
        return self

    def string1(self, text: str) -> "WireWriter":
        return self.var1(text.encode("utf-8"))

    def var2(self, data: bytes) -> "WireWriter":
        self.parts.append(struct.pack("<H", len(data)))
        self.parts.append(bytes(data))
        return self

    def bytes(self) -> bytes:
        return b"".join(self.parts)


def build_packet(seq: int, msg_id: tuple[int, ...], body: bytes, *, reliable: bool = False,
                 zerocode: bool = False, acks: list[int] | None = None,
                 host_id: bytes | None = None) -> bytes:
    """Build a full LL UDP packet (6-byte header + message id + body [+ ack tail])."""
    flags = 0
    if reliable:
        flags |= RELIABLE_FLAG
    payload = bytes(msg_id[:4] if len(msg_id) == 4 else msg_id) + body
    if zerocode:
        encoded = zerocode_encode(payload)
        if len(encoded) < len(payload):
            payload = encoded
            flags |= ZERO_CODE_FLAG
    if acks:
        flags |= ACK_FLAG
    header = struct.pack(">BIB", flags, seq & 0xFFFFFFFF, 0)
    out = bytearray(header)
    out.extend(payload)
    if acks:
        for ack in acks[:255]:
            out.extend(struct.pack(">I", ack & 0xFFFFFFFF))
        out.append(min(len(acks), 255))
    return bytes(out)


def parse_packet(data: bytes) -> dict[str, Any]:
    """Parse header, split ACK tail, zero-code-decode, return message id + payload."""
    if len(data) < 6:
        raise ValueError("packet shorter than header")
    flags = data[0]
    seq = struct.unpack(">I", data[1:5])[0]
    offset = data[5]
    body = data[6:]
    acks: list[int] = []
    if flags & ACK_FLAG:
        if not body:
            raise ValueError("ACK flag set but no ack tail")
        count = body[-1]
        tail_len = 1 + count * 4
        if tail_len > len(body):
            raise ValueError("invalid ACK tail")
        tail = body[-tail_len:-1]
        acks = [struct.unpack(">I", tail[i:i + 4])[0] for i in range(0, len(tail), 4)]
        body = body[:-tail_len]
    if flags & ZERO_CODE_FLAG:
        body = zerocode_decode(body)
        flags &= ~ZERO_CODE_FLAG
    if len(body) < 1:
        return {"flags": flags, "seq": seq, "offset": offset, "acks": acks, "id": (), "name": "Empty", "payload": b""}
    if body[0] != 0xFF:
        msg_id: tuple[int, ...] = (body[0],)
        pos = 1
    elif len(body) >= 4 and body[1] == 0xFF:
        msg_id = (0xFF, 0xFF, body[2], body[3])
        pos = 4
    else:
        msg_id = (0xFF, body[1])
        pos = 2
    pos += offset
    payload = body[pos:] if pos <= len(body) else b""
    return {
        "flags": flags, "seq": seq, "offset": offset, "acks": acks,
        "id": msg_id, "name": NAME_BY_ID.get(msg_id, f"Unknown-{msg_id}"),
        "payload": payload,
    }


# ---- message body codecs ----
def encode_use_circuit_code(circuit_code: int, session_id: str, agent_id: str) -> bytes:
    return WireWriter().u32(circuit_code).uuid(session_id).uuid(agent_id).bytes()


def encode_complete_agent_movement(agent_id: str, session_id: str, circuit_code: int) -> bytes:
    return WireWriter().uuid(agent_id).uuid(session_id).u32(circuit_code).bytes()


def encode_region_handshake_reply(agent_id: str, session_id: str, flags: int = 0x6) -> bytes:
    # flags: 0x4 = SUPPORTS_SELF_APPEARANCE, 0x2 = empty cache map
    return WireWriter().uuid(agent_id).uuid(session_id).u32(flags).bytes()


def encode_agent_update(agent_id: str, session_id: str, position: tuple[float, float, float] = (128.0, 128.0, 25.0),
                        look_at: tuple[float, float, float] = (1.0, 0.0, 0.0), *,
                        body_rotation: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0),
                        head_rotation: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0),
                        state: int = 0, control_flags: int = 0, flags: int = 0, far: float = 128.0) -> bytes:
    w = WireWriter()
    w.uuid(agent_id).uuid(session_id)
    w.raw(struct.pack("<4f", *body_rotation))
    w.raw(struct.pack("<4f", *head_rotation))
    w.u8(state)
    w.vec3(position)          # CameraCenter
    w.vec3(look_at)           # CameraAtAxis
    w.vec3((0.0, 1.0, 0.0))   # CameraLeftAxis
    w.vec3((0.0, 0.0, 1.0))   # CameraUpAxis
    w.f32(far).u32(control_flags).u8(flags)
    return w.bytes()


def encode_logout_request(agent_id: str, session_id: str) -> bytes:
    return WireWriter().uuid(agent_id).uuid(session_id).bytes()


def encode_complete_ping_check(ping_id: int) -> bytes:
    return WireWriter().u8(ping_id).bytes()


def encode_packet_ack(ids: list[int]) -> bytes:
    w = WireWriter().u8(len(ids))
    for i in ids[:255]:
        w.u32(i)
    return w.bytes()


def parse_region_handshake(payload: bytes) -> dict[str, Any]:
    r = WireReader(payload)
    region_flags = r.u32()
    sim_access = r.u8()
    sim_name = r.string1()
    sim_owner = r.uuid()
    is_estate_manager = r.u8() != 0
    water_height = r.f32()
    billable_factor = r.f32()
    cache_id = r.uuid()
    terrain_base = [r.uuid() for _ in range(4)]
    terrain_detail = [r.uuid() for _ in range(4)]
    start_heights = [r.f32() for _ in range(4)]
    height_ranges = [r.f32() for _ in range(4)]
    region_id = r.uuid()
    cpu_class_id = r.s32()
    cpu_ratio = r.s32()
    colo_name = r.string1()
    product_sku = r.string1()
    product_name = r.string1()
    flags_extended = None
    protocols = None
    if r.remaining() > 0:
        count = r.u8()
        if count > 0 and r.remaining() >= 16:
            flags_extended = r.u64()
            protocols = r.u64()
            # skip additional RegionInfo4 entries if any
            for _ in range(count - 1):
                if r.remaining() >= 16:
                    r.u64(); r.u64()
    return {
        "region_flags": region_flags, "sim_access": sim_access, "sim_name": sim_name,
        "sim_owner": sim_owner, "is_estate_manager": is_estate_manager,
        "water_height": water_height, "billable_factor": billable_factor,
        "cache_id": cache_id, "terrain_base": terrain_base, "terrain_detail": terrain_detail,
        "start_heights": start_heights, "height_ranges": height_ranges,
        "region_id": region_id, "cpu_class_id": cpu_class_id, "cpu_ratio": cpu_ratio,
        "colo_name": colo_name, "product_sku": product_sku, "product_name": product_name,
        "region_flags_extended": flags_extended, "region_protocols": protocols,
    }


def parse_agent_movement_complete(payload: bytes) -> dict[str, Any]:
    r = WireReader(payload)
    agent_id = r.uuid()
    session_id = r.uuid()
    position = r.vec3()
    look_at = r.vec3()
    region_handle = r.u64()
    timestamp = r.u32()
    channel_version = ""
    if r.remaining() >= 2:
        channel_version = r.string2()
    return {
        "agent_id": agent_id, "session_id": session_id, "position": position,
        "look_at": look_at, "region_handle": region_handle,
        "timestamp": timestamp, "channel_version": channel_version,
    }


def parse_start_ping_check(payload: bytes) -> int:
    return WireReader(payload).u8()


def parse_chat_from_simulator(payload: bytes) -> dict[str, Any]:
    r = WireReader(payload)
    out = {
        "from_name": r.string1(),
        "source_id": r.uuid(),
        "owner_id": r.uuid(),
        "source_type": r.u8(),
        "chat_type": r.u8(),
        "audible": r.u8(),
        "position": r.vec3(),
        "message": r.string2(),
    }
    return out


@dataclass
class RegionState:
    connected: bool = False
    circuit_acked: bool = False
    handshake_received: bool = False
    handshake_replied: bool = False
    movement_complete: bool = False
    region_name: str = ""
    region_id: str = ""
    position: tuple[float, float, float] = (128.0, 128.0, 25.0)
    look_at: tuple[float, float, float] = (1.0, 0.0, 0.0)
    region_handle: int = 0
    channel_version: str = ""
    sim_ip: str = ""
    sim_port: int = 0
    last_ping: int | None = None
    packets_in: int = 0
    packets_out: int = 0
    events: list[str] = field(default_factory=list)


class SlRegionClient:
    """Blocking UDP circuit client for one region (one region is enough for MVP)."""

    def __init__(self, login_result: dict[str, Any], *, timeout: float = 1.0,
                 on_event: Callable[[str, dict[str, Any]], None] | None = None,
                 socket_factory: Callable[..., socket.socket] = socket.socket):
        self.agent_id = login_result["agent_id"]
        self.session_id = login_result["session_id"]
        self.circuit_code = int(login_result["circuit_code"])
        self.sim_ip = login_result["sim_ip"]
        self.sim_port = int(login_result["sim_port"])
        self.region_x = login_result.get("region_x")
        self.region_y = login_result.get("region_y")
        self.seed_capability = login_result.get("seed_capability", "")
        self.timeout = timeout
        self.on_event = on_event
        self.sock: socket.socket | None = None
        self._socket_factory = socket_factory
        self.seq = 0
        self.outstanding: dict[int, dict[str, Any]] = {}
        self.received_reliable: set[int] = set()
        self.pending_acks: list[int] = []
        self._last_send_time = 0.0
        self.state = RegionState(sim_ip=self.sim_ip, sim_port=self.sim_port)
        self.start_time = 0.0

    # ---- low-level send/receive ----
    def _next_seq(self) -> int:
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        return self.seq

    def _emit(self, event: str, data: dict[str, Any] | None = None) -> None:
        self.state.events.append(event)
        if self.on_event:
            try:
                self.on_event(event, data or {})
            except Exception:
                pass

    def _send(self, msg_id: tuple[int, ...], body: bytes, *, reliable: bool = False,
              zerocode: bool = False, remember: bool = True) -> int:
        assert self.sock is not None
        seq = self._next_seq()
        acks = self.pending_acks[:250]
        if acks:
            # Keep any overflow for the next packet instead of dropping it.
            self.pending_acks = self.pending_acks[250:]
            pkt = build_packet(seq, msg_id, body, reliable=reliable, zerocode=zerocode, acks=acks)
            if len(acks) < 250 and self.pending_acks:
                # build_packet caps at 255; max 250 acks keeps tail small.
                pass
        else:
            pkt = build_packet(seq, msg_id, body, reliable=reliable, zerocode=zerocode)
        self.sock.send(pkt)
        self.state.packets_out += 1
        self._last_send_time = time.time()
        if reliable and remember:
            self.outstanding[seq] = {"packet": pkt, "msg_id": msg_id, "body": body,
                                     "sent": time.time(), "tries": 0, "zerocode": zerocode}
        return seq

    def _flush_acks_if_due(self, now: float, max_delay: float = 0.25) -> None:
        """Send a standalone PacketAck if no outgoing message piggybacked the ACKs."""
        if self.pending_acks and (now - self._last_send_time) >= max_delay:
            acks = self.pending_acks[:250]
            self.pending_acks = self.pending_acks[250:]
            self._send(MSG_PACKET_ACK, encode_packet_ack(acks), reliable=False)

    def _resend_due(self, now: float, retry_after: float = 2.0, max_tries: int = 5) -> None:
        assert self.sock is not None
        for seq, item in list(self.outstanding.items()):
            if now - item["sent"] >= retry_after:
                if item["tries"] >= max_tries:
                    self.outstanding.pop(seq, None)
                    continue
                item["tries"] += 1
                item["sent"] = now
                pkt = bytearray(item["packet"])
                pkt[0] |= RESENT_FLAG
                self.sock.send(bytes(pkt))
                self.state.packets_out += 1
                self._last_send_time = now

    def open(self) -> None:
        if self.sock is not None:
            return
        sock = self._socket_factory(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.25)
        sock.connect((socket.gethostbyname(self.sim_ip), self.sim_port))
        self.sock = sock
        self.start_time = time.time()

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    # ---- handshake / pump ----
    def start_handshake(self) -> None:
        self.open()
        self._emit("connecting", {"sim_ip": self.sim_ip, "sim_port": self.sim_port})
        body = encode_use_circuit_code(self.circuit_code, self.session_id, self.agent_id)
        seq = self._send(MSG_USE_CIRCUIT_CODE, body, reliable=True)
        self._emit("use_circuit_code_sent", {"seq": seq})
        # The simulator sends RegionHandshake immediately after circuit setup;
        # CompleteAgentMovement is sent once UseCircuitCode is ACKed and
        # RegionHandshake has been replied to (viewer sends it after ACK).

    def _handle_packet(self, raw: bytes) -> None:
        p = parse_packet(raw)
        self.state.packets_in += 1
        self._emit("packet_in", {"name": p["name"], "seq": p["seq"], "len": len(raw), "flags": p["flags"]})
        # Appended ACKs
        for ack in p["acks"]:
            item = self.outstanding.pop(ack, None)
            if item:
                self._on_acked(ack, item)
        # Queue ACKs: they are piggybacked on the next outgoing packet, or
        # flushed as a standalone PacketAck after 250 ms (same strategy as viewer).
        if p["flags"] & RELIABLE_FLAG:
            if p["seq"] not in self.received_reliable:
                self.received_reliable.add(p["seq"])
            if p["seq"] not in self.pending_acks:
                self.pending_acks.append(p["seq"])
        name = p["name"]
        payload = p["payload"]
        if p["id"] == MSG_PACKET_ACK:
            r = WireReader(payload)
            count = r.u8()
            for _ in range(count):
                if r.remaining() < 4:
                    break
                ack = r.u32()
                item = self.outstanding.pop(ack, None)
                if item:
                    self._on_acked(ack, item)
        elif p["id"] == MSG_REGION_HANDSHAKE:
            info = parse_region_handshake(payload)
            self.state.handshake_received = True
            self.state.region_name = info["sim_name"]
            self.state.region_id = info["region_id"]
            self._emit("region_handshake", info)
            reply = encode_region_handshake_reply(self.agent_id, self.session_id)
            self._send(MSG_REGION_HANDSHAKE_REPLY, reply, reliable=True, zerocode=True)
            self.state.handshake_replied = True
            self._emit("region_handshake_reply_sent", {})
            self._maybe_send_complete_movement()
        elif p["id"] == MSG_AGENT_MOVEMENT_COMPLETE:
            info = parse_agent_movement_complete(payload)
            if info["agent_id"].lower() != self.agent_id.lower():
                self._emit("agent_movement_complete_mismatch", {"agent_id": info["agent_id"]})
                return
            self.state.movement_complete = True
            self.state.connected = True
            self.state.position = info["position"]
            self.state.look_at = info["look_at"]
            self.state.region_handle = info["region_handle"]
            self.state.channel_version = info["channel_version"]
            self._emit("agent_movement_complete", info)
            self.send_agent_update()
        elif p["id"] == MSG_START_PING_CHECK:
            ping_id = parse_start_ping_check(payload)
            self.state.last_ping = ping_id
            self._send(MSG_COMPLETE_PING_CHECK, encode_complete_ping_check(ping_id), reliable=False)
            self._emit("ping", {"ping_id": ping_id})
        elif p["id"] == MSG_CHAT_FROM_SIMULATOR:
            try:
                chat = parse_chat_from_simulator(payload)
                self._emit("chat", chat)
            except Exception as exc:
                self._emit("chat_parse_error", {"error": str(exc)})
        elif p["id"] == MSG_LOGOUT_REPLY:
            self._emit("logout_reply", {})
        elif p["id"] in (MSG_COARSE_LOCATION_UPDATE, MSG_OBJECT_UPDATE, MSG_IMPROVED_TERSE_UPDATE,
                        MSG_KILL_OBJECT, MSG_OBJECT_UPDATE_COMPRESSED):
            self._emit("world_message", {"id": list(p["id"]), "name": name, "len": len(payload)})

    def _on_acked(self, seq: int, item: dict[str, Any]) -> None:
        mid = item["msg_id"]
        if mid == MSG_USE_CIRCUIT_CODE:
            self.state.circuit_acked = True
            self._emit("use_circuit_code_acked", {"seq": seq})
            self._maybe_send_complete_movement()
        elif mid == MSG_COMPLETE_AGENT_MOVEMENT:
            self._emit("complete_agent_movement_acked", {"seq": seq})
        elif mid == MSG_REGION_HANDSHAKE_REPLY:
            self._emit("region_handshake_reply_acked", {"seq": seq})

    def _maybe_send_complete_movement(self) -> None:
        if getattr(self, "_movement_sent", False):
            return
        if not self.state.circuit_acked:
            return
        # Viewer waits for UseCircuitCode ACK, then sends CompleteAgentMovement
        # (RegionHandshake is processed in parallel; no hard gate).
        self._movement_sent = True
        body = encode_complete_agent_movement(self.agent_id, self.session_id, self.circuit_code)
        seq = self._send(MSG_COMPLETE_AGENT_MOVEMENT, body, reliable=True)
        self._emit("complete_agent_movement_sent", {"seq": seq})

    def poll_once(self, timeout: float | None = None) -> bool:
        """Receive/process at most one packet. Returns True if a packet was handled."""
        if self.sock is None:
            return False
        old_timeout = self.sock.gettimeout()
        self.sock.settimeout(self.timeout if timeout is None else timeout)
        try:
            try:
                raw, _addr = self.sock.recvfrom(4096)
            except socket.timeout:
                raw = b""
            except OSError as exc:
                if getattr(exc, "errno", None) == 10054:  # ECONNRESET (ICMP)
                    self._emit("connection_reset", {})
                    return False
                raise
        finally:
            try:
                self.sock.settimeout(old_timeout)
            except OSError:
                pass
        self._resend_due(time.time())
        if not raw:
            self._flush_acks_if_due(time.time())
            return False
        try:
            self._handle_packet(raw)
        except Exception as exc:
            self._emit("packet_error", {"error": str(exc), "len": len(raw)})
        self._flush_acks_if_due(time.time())
        return True

    def send_agent_update(self) -> None:
        if self.sock is None or self.state.region_handle == 0 and not self.state.movement_complete:
            # allow caller to send even if region handle unknown (movement complete gives real pos)
            pass
        body = encode_agent_update(
            self.agent_id, self.session_id,
            position=self.state.position, look_at=self.state.look_at,
        )
        self._send(MSG_AGENT_UPDATE, body, reliable=False, zerocode=True)

    def pump(self, seconds: float, *, update_interval: float = 1.0) -> None:
        self.open()
        end = time.time() + seconds
        next_update = time.time() + update_interval
        next_keepalive = time.time() + 1.0
        while time.time() < end and not self.state.connected:
            self.poll_once(min(0.25, max(0.01, end - time.time())))
            if time.time() >= next_keepalive and not self.received_reliable:
                self._resend_due(time.time(), retry_after=0, max_tries=5)
            next_keepalive = time.time() + 0.5
        # Even after connected, pump until `seconds` to process ping/chat/world.
        while time.time() < end:
            self.poll_once(min(0.2, max(0.01, end - time.time())))
            now = time.time()
            if self.state.movement_complete and now >= next_update:
                self.send_agent_update()
                next_update = now + update_interval

    def logout(self, wait: float = 1.5) -> None:
        if self.sock is None:
            return
        try:
            body = encode_logout_request(self.agent_id, self.session_id)
            self._send(MSG_LOGOUT_REQUEST, body, reliable=True)
            end = time.time() + wait
            while time.time() < end and "logout_reply" not in self.state.events:
                self.poll_once(min(0.2, max(0.01, end - time.time())))
        finally:
            self._emit("logout_requested", {})
            self.state.connected = False
            self.close()
