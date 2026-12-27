"""Second Life UDP world-state decoders and semantic object store (stdlib only).

Decodes incoming region UDP messages into structured world state ready for
lightweight three.js rendering on mobile browsers:
  - ObjectUpdate (High 12, 0x0C)
  - ObjectUpdateCompressed (High 13, 0x0D)
  - ImprovedTerseObjectUpdate (High 15, 0x0F)
  - CoarseLocationUpdate (Medium 6, 0xFF 0x06)
  - KillObject (High 16, 0x10)
  - ChatFromViewer (Low 80, 0xFF 0xFF 0x00 0x50) encoder

Also implements Host-side semantic prioritization (P0..P4) and 3D AdBlock
filtering so mobile clients only receive meaningful geometry within draw range.
"""
from __future__ import annotations

import math
import struct
import threading
import uuid
import time
import uuid as _uuid
from dataclasses import dataclass, field
from typing import Any

from .sl_region import WireReader, WireWriter

# Second Life PCode constants (llprimitive.h)
PCODE_PRIM = 9
PCODE_AVATAR = 47
PCODE_GRASS = 95
PCODE_NEW_TREE = 111
PCODE_PARTICLE_SYS = 143
PCODE_TREE = 255

# ObjectUpdateCompressed flags (llviewerobject.cpp)
COMP_FLAG_SCRATCH_PAD = 0x01
COMP_FLAG_TREE = 0x02
COMP_FLAG_TEXT = 0x04
COMP_FLAG_PARTICLES = 0x08
COMP_FLAG_SOUND = 0x10
COMP_FLAG_PARENT = 0x20
COMP_FLAG_TEXTURE_ANIM = 0x40
COMP_FLAG_ANGULAR_VEL = 0x80
COMP_FLAG_NAME_VALUES = 0x100
COMP_FLAG_MEDIA_URL = 0x200

# SL AgentUpdate control flags (llagentconstants.h)
AGENT_CONTROL_AT_POS = 0x00000001       # forward
AGENT_CONTROL_AT_NEG = 0x00000002       # backward
AGENT_CONTROL_LEFT_POS = 0x00000004     # strafe left
AGENT_CONTROL_LEFT_NEG = 0x00000008     # strafe right
AGENT_CONTROL_UP_POS = 0x00000010       # jump / fly up
AGENT_CONTROL_UP_NEG = 0x00000020       # crouch / fly down
AGENT_CONTROL_YAW_POS = 0x00000100      # turn left
AGENT_CONTROL_YAW_NEG = 0x00000200      # turn right
AGENT_CONTROL_FAST_AT = 0x00000400      # run
AGENT_CONTROL_FLY = 0x00002000
AGENT_CONTROL_STOP = 0x00004000
AGENT_CONTROL_STAND_UP = 0x00040000
AGENT_CONTROL_SIT_ON_GROUND = 0x00080000


def unpack_quat3(x: float, y: float, z: float) -> tuple[float, float, float, float]:
    """Reconstruct unit quaternion w from 3 vector components (SL wire format)."""
    t = 1.0 - (x * x + y * y + z * z)
    w = math.sqrt(t) if t > 0.0 else 0.0
    return (x, y, z, w)


def _dequantize_u16(val: int, lower: float, upper: float) -> float:
    return lower + (float(val) / 65535.0) * (upper - lower)


def _read_cstr(r: WireReader) -> str:
    """Read a NUL-terminated UTF-8 string from WireReader."""
    start = r.pos
    idx = r.data.find(b"\x00", start)
    if idx == -1:
        raw = r.take(r.remaining())
    else:
        raw = r.take(idx - start)
        r.take(1)  # consume NUL
    return raw.decode("utf-8", errors="replace")


def _parse_object_data_blob(blob: bytes) -> dict[str, Any]:
    """Decode the variable-length ObjectData motion blob inside ObjectUpdate."""
    n = len(blob)
    out: dict[str, Any] = {}
    if n == 60 or n == 76:
        offset = 16 if n == 76 else 0  # 76-byte avatar blob starts with 16-byte foot plane
        pos = struct.unpack_from("<3f", blob, offset)
        vel = struct.unpack_from("<3f", blob, offset + 12)
        acc = struct.unpack_from("<3f", blob, offset + 24)
        rx, ry, rz = struct.unpack_from("<3f", blob, offset + 36)
        ang = struct.unpack_from("<3f", blob, offset + 48)
        out["position"] = pos
        out["velocity"] = vel
        out["acceleration"] = acc
        out["rotation"] = unpack_quat3(rx, ry, rz)
        out["angular_velocity"] = ang
    elif n == 32 or n == 48:
        offset = 16 if n == 48 else 0
        pos = struct.unpack_from("<3f", blob, offset)
        vx, vy, vz = struct.unpack_from("<3H", blob, offset + 12)
        rx, ry, rz, rw = struct.unpack_from("<4H", blob, offset + 24)
        out["position"] = pos
        out["velocity"] = (
            _dequantize_u16(vx, -128.0, 128.0),
            _dequantize_u16(vy, -128.0, 128.0),
            _dequantize_u16(vz, -128.0, 128.0),
        )
        out["rotation"] = (
            _dequantize_u16(rx, -1.0, 1.0),
            _dequantize_u16(ry, -1.0, 1.0),
            _dequantize_u16(rz, -1.0, 1.0),
            _dequantize_u16(rw, -1.0, 1.0),
        )
    elif n >= 16:
        # 16-byte minimal blob: position (12) + 4-byte packed rot or flags
        out["position"] = struct.unpack_from("<3f", blob, 0)
    return out


ZERO_UUID = "00000000-0000-0000-0000-000000000000"
EXTRA_PARAM_MESH = 0x0060


def parse_extra_params(blob: bytes) -> dict[str, Any]:
    """Extract mesh UUID (type 0x0060) from SL ExtraParams binary block."""
    if not blob or len(blob) < 7:
        return {"mesh_id": ""}
    count = blob[0]
    pos = 1
    n = len(blob)
    mesh_id = ""
    for _ in range(count):
        if pos + 6 > n:
            break
        ptype, psize = struct.unpack_from("<HI", blob, pos)
        pos += 6
        if pos + psize > n:
            break
        if ptype == EXTRA_PARAM_MESH and psize >= 16:
            cand = str(_uuid.UUID(bytes=blob[pos:pos + 16]))
            if cand != ZERO_UUID:
                mesh_id = cand
        pos += psize
    return {"mesh_id": mesh_id}


def parse_texture_entry(blob: bytes) -> dict[str, Any]:
    """Extract default surface texture UUID and RGBA color from SL TextureEntry bytes."""
    if not blob or len(blob) < 16:
        return {"texture_id": "", "color": None}
    tex_id = str(_uuid.UUID(bytes=blob[:16]))
    if tex_id == ZERO_UUID:
        tex_id = ""
    # Skip per-face texture UUID overrides until 0x00 terminator
    pos = 16
    n = len(blob)
    while pos < n:
        face_bits = blob[pos]
        pos += 1
        if face_bits == 0:
            break
        # Handle extended face bitfield (MSB set continues)
        while (face_bits & 0x80) and pos < n:
            face_bits = blob[pos]
            pos += 1
        pos += 16  # skip override UUID
    color = None
    if pos + 4 <= n:
        r, g, b, a_inv = blob[pos], blob[pos + 1], blob[pos + 2], blob[pos + 3]
        color = [round(r / 255.0, 3), round(g / 255.0, 3), round(b / 255.0, 3), round((255 - a_inv) / 255.0, 3)]
    return {"texture_id": tex_id, "color": color}


def encode_object_grab(agent_id: str, session_id: str, local_id: int) -> bytes:
    """Encode ObjectGrab (Low 117, 0xFF 0xFF 0x00 0x75)."""
    w = WireWriter()
    w.uuid(agent_id).uuid(session_id)
    w.u32(int(local_id) & 0xFFFFFFFF).vec3((0.0, 0.0, 0.0))
    w.u8(0)  # SurfaceInfo count = 0
    return w.bytes()


def encode_object_degrab(agent_id: str, session_id: str, local_id: int) -> bytes:
    """Encode ObjectDeGrab (Low 119, 0xFF 0xFF 0x00 0x77)."""
    w = WireWriter()
    w.uuid(agent_id).uuid(session_id)
    w.u32(int(local_id) & 0xFFFFFFFF)
    w.u8(0)  # SurfaceInfo count = 0
    return w.bytes()


def encode_agent_request_sit(agent_id: str, session_id: str, target_id: str,
                             offset: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> bytes:
    """Encode AgentRequestSit (Low 6, 0xFF 0xFF 0x00 0x06)."""
    return WireWriter().uuid(agent_id).uuid(session_id).uuid(target_id).vec3(offset).bytes()


def encode_teleport_location_request(agent_id: str, session_id: str, region_handle: int,
                                     position: tuple[float, float, float],
                                     look_at: tuple[float, float, float] = (1.0, 0.0, 0.0)) -> bytes:
    """Encode TeleportLocationRequest (Low 63, 0xFF 0xFF 0x00 0x3F)."""
    return WireWriter().uuid(agent_id).uuid(session_id).u64(int(region_handle)).vec3(position).vec3(look_at).bytes()


def parse_name_value_pairs(nv_text: str) -> dict[str, str]:
    """Parse SL NameValue lines ('FirstName STRING RW SV Alice\\nLastName ...')."""
    result: dict[str, str] = {}
    for line in nv_text.splitlines():
        parts = line.strip().split(" ", 4)
        if len(parts) >= 5:
            result[parts[0]] = parts[4].strip()
    return result


def parse_object_update(payload: bytes) -> dict[str, Any]:
    """Decode ObjectUpdate (High 12, 0x0C)."""
    r = WireReader(payload)
    region_handle = r.u64()
    time_dilation = r.u16() / 65535.0
    count = r.u8()
    objects: list[dict[str, Any]] = []
    for _ in range(count):
        if r.remaining() < 36:
            break
        local_id = r.u32()
        state = r.u8()
        full_id = r.uuid()
        crc = r.u32()
        pcode = r.u8()
        material = r.u8()
        click_action = r.u8()
        scale = r.vec3()
        obj_blob = r.var1()
        motion = _parse_object_data_blob(obj_blob)
        parent_id = r.u32()
        update_flags = r.u32()
        # Path + Profile parameters (22 bytes total)
        path_curve = r.u8()
        profile_curve = r.u8()
        r.take(20)  # path/profile begin, end, scale, shear, twist, taper, hollow, etc.
        texture_entry = parse_texture_entry(r.var2())
        _texture_anim = r.var1()
        name_value = r.string2()
        _data = r.var2()
        text = r.string1()
        _text_color = r.take(4)
        media_url = r.string1()
        _ps_block = r.var1()
        extra_params = parse_extra_params(r.var1())
        _sound = r.uuid()
        owner_id = r.uuid()
        _gain = r.f32()
        _flags = r.u8()
        _radius = r.f32()
        _joint_type = r.u8()
        _joint_pivot = r.vec3()
        _joint_axis = r.vec3()

        nv = parse_name_value_pairs(name_value) if name_value else {}
        display_name = ""
        if "FirstName" in nv:
            last = nv.get("LastName", "")
            display_name = f"{nv['FirstName']} {last}".strip() if last and last != "Resident" else nv["FirstName"]

        objects.append({
            "local_id": local_id,
            "full_id": full_id,
            "parent_id": parent_id,
            "pcode": pcode,
            "state": state,
            "crc": crc,
            "material": material,
            "click_action": click_action,
            "update_flags": update_flags,
            "path_curve": path_curve,
            "profile_curve": profile_curve,
            "scale": scale,
            "position": motion.get("position", (0.0, 0.0, 0.0)),
            "velocity": motion.get("velocity", (0.0, 0.0, 0.0)),
            "rotation": motion.get("rotation", (0.0, 0.0, 0.0, 1.0)),
            "text": text,
            "media_url": media_url,
            "owner_id": owner_id,
            "name": display_name,
            "texture_id": texture_entry["texture_id"],
            "color": texture_entry["color"],
            "mesh_id": extra_params["mesh_id"],
        })
    return {
        "region_handle": region_handle,
        "time_dilation": time_dilation,
        "objects": objects,
    }


def parse_object_update_compressed(payload: bytes) -> dict[str, Any]:
    """Decode ObjectUpdateCompressed (High 13, 0x0D)."""
    r = WireReader(payload)
    region_handle = r.u64()
    time_dilation = r.u16() / 65535.0
    count = r.u8()
    objects: list[dict[str, Any]] = []
    for _ in range(count):
        if r.remaining() < 6:
            break
        update_flags = r.u32()
        raw = r.var2()
        if len(raw) < 62:
            continue
        dr = WireReader(raw)
        full_id = dr.uuid()
        local_id = dr.u32()
        pcode = dr.u8()
        state = dr.u8()
        crc = dr.u32()
        material = dr.u8()
        click_action = dr.u8()
        scale = dr.vec3()
        position = dr.vec3()
        rx, ry, rz = dr.vec3()
        rotation = unpack_quat3(rx, ry, rz)
        comp_flags = dr.u32()
        owner_id = dr.uuid() if dr.remaining() >= 16 else ""
        parent_id = 0
        text = ""
        name = ""
        media_url = ""
        if (comp_flags & COMP_FLAG_ANGULAR_VEL) and dr.remaining() >= 12:
            dr.vec3()
        if (comp_flags & COMP_FLAG_PARENT) and dr.remaining() >= 4:
            parent_id = dr.u32()
        if (comp_flags & COMP_FLAG_TREE) and dr.remaining() >= 1:
            dr.u8()
        elif (comp_flags & COMP_FLAG_SCRATCH_PAD) and dr.remaining() >= 1:
            n_sp = dr.u8()
            if dr.remaining() >= n_sp:
                dr.take(n_sp)
        if (comp_flags & COMP_FLAG_TEXT) and dr.remaining() >= 1:
            text = _read_cstr(dr)
            if dr.remaining() >= 4:
                dr.take(4)  # text color
        if (comp_flags & COMP_FLAG_MEDIA_URL) and dr.remaining() >= 1:
            media_url = _read_cstr(dr)
        if (comp_flags & COMP_FLAG_PARTICLES) and dr.remaining() >= 86:
            dr.take(86)
        # Skip ExtraParams / Sound / NameValues safely if present
        if (comp_flags & COMP_FLAG_NAME_VALUES) and dr.remaining() >= 1:
            nv_text = _read_cstr(dr)
            nv = parse_name_value_pairs(nv_text)
            if "FirstName" in nv:
                last = nv.get("LastName", "")
                name = f"{nv['FirstName']} {last}".strip() if last and last != "Resident" else nv["FirstName"]

        objects.append({
            "local_id": local_id,
            "full_id": full_id,
            "parent_id": parent_id,
            "pcode": pcode,
            "state": state,
            "crc": crc,
            "material": material,
            "click_action": click_action,
            "update_flags": update_flags,
            "scale": scale,
            "position": position,
            "velocity": (0.0, 0.0, 0.0),
            "rotation": rotation,
            "text": text,
            "media_url": media_url,
            "owner_id": owner_id,
            "name": name,
        })
    return {
        "region_handle": region_handle,
        "time_dilation": time_dilation,
        "objects": objects,
    }


def parse_improved_terse_object_update(payload: bytes) -> dict[str, Any]:
    """Decode ImprovedTerseObjectUpdate (High 15, 0x0F)."""
    r = WireReader(payload)
    region_handle = r.u64()
    time_dilation = r.u16() / 65535.0
    count = r.u8()
    updates: list[dict[str, Any]] = []
    for _ in range(count):
        if r.remaining() < 3:
            break
        data = r.var1()
        tex_entry = parse_texture_entry(r.var2())
        if len(data) < 30:
            continue
        dr = WireReader(data)
        local_id = dr.u32()
        state = dr.u8()
        is_avatar = dr.u8() != 0
        if is_avatar:
            if dr.remaining() < 16 + 24:
                continue
            dr.take(16)  # collision plane
        if dr.remaining() < 24:
            continue
        position = dr.vec3()
        vx, vy, vz = dr.u16(), dr.u16(), dr.u16()
        _ax, _ay, _az = dr.u16(), dr.u16(), dr.u16()
        if dr.remaining() >= 8:
            rx, ry, rz, rw = dr.u16(), dr.u16(), dr.u16(), dr.u16()
            rotation = (
                _dequantize_u16(rx, -1.0, 1.0),
                _dequantize_u16(ry, -1.0, 1.0),
                _dequantize_u16(rz, -1.0, 1.0),
                _dequantize_u16(rw, -1.0, 1.0),
            )
        else:
            rotation = (0.0, 0.0, 0.0, 1.0)
        updates.append({
            "local_id": local_id,
            "state": state,
            "is_avatar": is_avatar,
            "position": position,
            "velocity": (
                _dequantize_u16(vx, -128.0, 128.0),
                _dequantize_u16(vy, -128.0, 128.0),
                _dequantize_u16(vz, -128.0, 128.0),
            ),
            "rotation": rotation,
            "texture_id": tex_entry["texture_id"],
            "color": tex_entry["color"],
        })
    return {
        "region_handle": region_handle,
        "time_dilation": time_dilation,
        "updates": updates,
    }


def parse_coarse_location_update(payload: bytes) -> dict[str, Any]:
    """Decode CoarseLocationUpdate (Medium 6, 0xFF 0x06)."""
    r = WireReader(payload)
    loc_count = r.u8()
    coords: list[tuple[float, float, float]] = []
    for _ in range(loc_count):
        if r.remaining() < 3:
            break
        x = float(r.u8())
        y = float(r.u8())
        z = float(r.u8()) * 4.0
        coords.append((x, y, z))
    you_idx = -1
    prey_idx = -1
    if r.remaining() >= 4:
        you_idx = struct.unpack("<h", r.take(2))[0]
        prey_idx = struct.unpack("<h", r.take(2))[0]
    agent_ids: list[str] = []
    if r.remaining() >= 1:
        id_count = r.u8()
        for _ in range(id_count):
            if r.remaining() < 16:
                break
            agent_ids.append(r.uuid())
    avatars: list[dict[str, Any]] = []
    for idx, pos in enumerate(coords):
        aid = agent_ids[idx] if idx < len(agent_ids) else f"coarse-{idx}"
        avatars.append({
            "agentId": aid,
            "position": [pos[0], pos[1], pos[2]],
            "isSelf": idx == you_idx,
            "isPrey": idx == prey_idx,
        })
    return {"youIndex": you_idx, "preyIndex": prey_idx, "avatars": avatars}


def parse_kill_object(payload: bytes) -> list[int]:
    """Decode KillObject (High 16, 0x10) -> list of removed local IDs."""
    r = WireReader(payload)
    count = r.u8()
    ids: list[int] = []
    for _ in range(count):
        if r.remaining() < 4:
            break
        ids.append(r.u32())
    return ids


def encode_chat_from_viewer(agent_id: str, session_id: str, message: str, *,
                            chat_type: int = 1, channel: int = 0) -> bytes:
    """Encode ChatFromViewer (Low 80, 0xFF 0xFF 0x00 0x50).

    chat_type: 0=whisper, 1=normal, 2=shout.
    """
    clean = str(message).replace("\x00", "")
    raw = clean.encode("utf-8")[:1022] + b"\x00"
    w = WireWriter()
    w.uuid(agent_id).uuid(session_id)
    w.var2(raw)
    w.u8(int(chat_type) & 0xFF)
    w.raw(struct.pack("<i", int(channel)))
    return w.bytes()


def quat_mul(a: tuple[float, float, float, float],
             b: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def quat_rotate_vec(q: tuple[float, float, float, float],
                    v: tuple[float, float, float]) -> tuple[float, float, float]:
    qx, qy, qz, qw = q
    vx, vy, vz = v
    tx = 2.0 * (qy * vz - qz * vy)
    ty = 2.0 * (qz * vx - qx * vz)
    tz = 2.0 * (qx * vy - qy * vx)
    return (
        vx + qw * tx + (qy * tz - qz * ty),
        vy + qw * ty + (qz * tx - qx * tz),
        vz + qw * tz + (qx * ty - qy * tx),
    )


def _dist3(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    dx = a[0] - b[0]
    dy = a[1] - b[1]
    dz = a[2] - b[2]
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def classify_priority(obj: dict[str, Any], dist: float) -> tuple[str, float]:
    """Assign mobile streaming priority tier (P0..P4) and semantic weight."""
    pcode = int(obj.get("pcode", PCODE_PRIM))
    click = int(obj.get("click_action", 0))
    has_text = bool(obj.get("text"))
    if pcode == PCODE_AVATAR and dist < 15.0:
        return ("P0", 10.0)
    if click > 0 or has_text:
        return ("P1", 6.0)
    if dist < 32.0:
        return ("P2", 3.0)
    if dist < 64.0:
        return ("P3", 1.0)
    return ("P4", 0.3)


def is_adblock_clutter(obj: dict[str, Any]) -> bool:
    """Host-side 3D AdBlock: filter non-interactive microscopic/script-box clutter."""
    pcode = int(obj.get("pcode", PCODE_PRIM))
    if pcode == PCODE_AVATAR:
        return False
    if int(obj.get("click_action", 0)) > 0 or obj.get("text"):
        return False
    scale = obj.get("scale") or (0.5, 0.5, 0.5)
    sx, sy, sz = float(scale[0]), float(scale[1]), float(scale[2])
    max_dim = max(sx, sy, sz)
    vol = sx * sy * sz
    # Tiny non-interactive script boxes (< 0.08m on all axes or near-zero volume)
    if max_dim < 0.08 or vol < 1e-4:
        return True
    # Particle-only emitters with no interaction
    if pcode == PCODE_PARTICLE_SYS:
        return True
    return False


# Standard built-in Second Life animation UUIDs (from llanimationstates.cpp)
SL_ANIM_POSE_MAP: dict[str, str] = {
    "6ed24bd8-91aa-4b12-ccc7-c97c857ab4e0": "walk",
    "05ddbff8-aaa9-92a1-2b74-8fe77a29b445": "run",
    "1a5fe8ac-a804-8a5d-7cbd-56bd83184568": "sit",
    "1c7600d6-661f-b87b-efe2-d7421eb93c86": "sit",
    "aec4610c-757f-bc4e-c092-c6e9caf18daf": "fly",
    "4ae8016b-31b9-03bb-c401-b1ea941db41d": "fly",
    "c541c47f-e0c0-058b-ad1a-d6ae3a4584d9": "typing",
    "2408fe9e-df1d-1d7d-f4ff-1384fa7b350f": "stand",
}
_POSE_PRIORITY = {"sit": 5, "fly": 4, "run": 3, "walk": 2, "typing": 1, "stand": 0}


def infer_avatar_pose(anim_ids: list[str]) -> str:
    best = "stand"
    best_pri = 0
    for aid in anim_ids:
        pose = SL_ANIM_POSE_MAP.get(str(aid or "").lower())
        if pose and _POSE_PRIORITY.get(pose, 0) > best_pri:
            best = pose
            best_pri = _POSE_PRIORITY[pose]
    return best


def parse_avatar_animation(payload: bytes) -> dict[str, Any]:
    """Decode AvatarAnimation (Low 20): active animation UUIDs for an avatar."""
    r = WireReader(payload)
    agent_id = r.uuid()
    count = r.u8() if r.remaining() >= 1 else 0
    anims: list[str] = []
    for _ in range(min(count, 64)):
        if r.remaining() < 20:
            break
        anim_id = r.uuid()
        _seq_id = r.s32()
        anims.append(anim_id)
    return {
        "agent_id": agent_id,
        "animations": anims,
        "pose": infer_avatar_pose(anims),
    }


def _parse_te_face_textures(te: bytes) -> tuple[str, dict[int, str], list[float] | None]:
    """Extract default texture UUID, per-face texture overrides (e.g. baked slots 8/9/10), and default RGBA."""
    if not te or len(te) < 16:
        return "", {}, None
    default_tex = str(uuid.UUID(bytes=te[:16]))
    overrides: dict[int, str] = {}
    pos = 16
    while pos < len(te):
        b = te[pos]
        pos += 1
        if b == 0:
            break
        bitfield = b & 0x7F
        while (b & 0x80) and pos < len(te):
            b = te[pos]
            pos += 1
            bitfield = (bitfield << 7) | (b & 0x7F)
        if pos + 16 > len(te):
            break
        face_tex = str(uuid.UUID(bytes=te[pos:pos + 16]))
        pos += 16
        for face_idx in range(32):
            if bitfield & (1 << face_idx):
                overrides[face_idx] = face_tex
    color = None
    if pos + 4 <= len(te):
        r_b, g_b, b_b, a_b = te[pos], te[pos + 1], te[pos + 2], te[pos + 3]
        color = [round((255 - r_b) / 255.0, 3), round((255 - g_b) / 255.0, 3),
                 round((255 - b_b) / 255.0, 3), round((255 - a_b) / 255.0, 3)]
    return default_tex, overrides, color


def parse_avatar_appearance(payload: bytes) -> dict[str, Any]:
    """Decode AvatarAppearance (Low 158): baked texture UUIDs (head/upper/lower) & height param."""
    r = WireReader(payload)
    agent_id = r.uuid()
    is_trial = bool(r.u8())
    te = r.var2() if r.remaining() >= 2 else b""
    default_tex, overrides, color = _parse_te_face_textures(te)
    visual_params: list[int] = []
    if r.remaining() >= 1:
        vp_count = r.u8()
        for _ in range(min(vp_count, 255)):
            if r.remaining() < 1:
                break
            visual_params.append(r.u8())
    head_tex = overrides.get(8, "") or default_tex
    upper_tex = overrides.get(9, "") or default_tex
    lower_tex = overrides.get(10, "") or default_tex
    height_m = round(1.55 + (visual_params[33] / 255.0) * 0.60, 2) if len(visual_params) > 33 else 1.80
    return {
        "agent_id": agent_id,
        "is_trial": is_trial,
        "head_tex_id": head_tex,
        "upper_tex_id": upper_tex,
        "lower_tex_id": lower_tex,
        "color": color,
        "height_m": height_m,
    }


@dataclass
class SlWorldState:
    """Thread-safe in-memory world state for one live Second Life region."""

    water_height: float = 20.0
    time_dilation: float = 1.0
    revision: int = 0
    layer_packets: int = 0
    objects: dict[int, dict[str, Any]] = field(default_factory=dict)
    coarse_avatars: list[dict[str, Any]] = field(default_factory=list)
    avatar_animations: dict[str, dict[str, Any]] = field(default_factory=dict)
    avatar_appearances: dict[str, dict[str, Any]] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def set_region_info(self, *, water_height: float | None = None) -> None:
        with self._lock:
            if water_height is not None and math.isfinite(water_height):
                self.water_height = float(water_height)
                self.revision += 1

    def apply_object_updates(self, parsed: dict[str, Any]) -> int:
        objs = parsed.get("objects") or []
        now = time.time()
        with self._lock:
            if "time_dilation" in parsed:
                self.time_dilation = float(parsed["time_dilation"])
            for o in objs:
                lid = int(o["local_id"])
                existing = self.objects.get(lid)
                if existing is None:
                    entry = dict(o)
                    entry["updated_at"] = now
                    self.objects[lid] = entry
                else:
                    existing.update({k: v for k, v in o.items() if v != "" or k not in existing})
                    existing["updated_at"] = now
            if objs:
                self.revision += 1
            return len(objs)

    def apply_terse_updates(self, parsed: dict[str, Any]) -> int:
        updates = parsed.get("updates") or []
        now = time.time()
        with self._lock:
            if "time_dilation" in parsed:
                self.time_dilation = float(parsed["time_dilation"])
            for u in updates:
                lid = int(u["local_id"])
                existing = self.objects.get(lid)
                if existing is None:
                    self.objects[lid] = {
                        "local_id": lid,
                        "full_id": "",
                        "parent_id": 0,
                        "pcode": PCODE_AVATAR if u.get("is_avatar") else PCODE_PRIM,
                        "state": u.get("state", 0),
                        "click_action": 0,
                        "scale": (0.6, 0.6, 1.8) if u.get("is_avatar") else (1.0, 1.0, 1.0),
                        "position": u.get("position", (0.0, 0.0, 0.0)),
                        "velocity": u.get("velocity", (0.0, 0.0, 0.0)),
                        "rotation": u.get("rotation", (0.0, 0.0, 0.0, 1.0)),
                        "text": "",
                        "name": "",
                        "updated_at": now,
                    }
                else:
                    existing["position"] = u.get("position", existing.get("position", (0.0, 0.0, 0.0)))
                    existing["velocity"] = u.get("velocity", existing.get("velocity", (0.0, 0.0, 0.0)))
                    existing["rotation"] = u.get("rotation", existing.get("rotation", (0.0, 0.0, 0.0, 1.0)))
                    existing["state"] = u.get("state", existing.get("state", 0))
                    if u.get("is_avatar"):
                        existing["pcode"] = PCODE_AVATAR
                    if u.get("texture_id"):
                        existing["texture_id"] = u["texture_id"]
                    if u.get("color"):
                        existing["color"] = u["color"]
                    existing["updated_at"] = now
            if updates:
                self.revision += 1
            return len(updates)

    def apply_coarse_locations(self, parsed: dict[str, Any]) -> int:
        avs = parsed.get("avatars") or []
        with self._lock:
            self.coarse_avatars = list(avs)
            self.revision += 1
            return len(avs)

    def apply_kill_objects(self, ids: list[int]) -> int:
        removed = 0
        with self._lock:
            for lid in ids:
                if self.objects.pop(int(lid), None) is not None:
                    removed += 1
            if removed:
                self.revision += 1
            return removed

    def note_layer_data(self) -> None:
        with self._lock:
            self.layer_packets += 1

    def apply_avatar_animation(self, info: dict[str, Any]) -> None:
        aid = str(info.get("agent_id") or "").lower()
        if not aid:
            return
        with self._lock:
            self.avatar_animations[aid] = {
                "pose": str(info.get("pose") or "stand"),
                "count": len(info.get("animations") or []),
            }
            self.revision += 1

    def apply_avatar_appearance(self, info: dict[str, Any]) -> None:
        aid = str(info.get("agent_id") or "").lower()
        if not aid:
            return
        with self._lock:
            self.avatar_appearances[aid] = {
                "headTexId": str(info.get("head_tex_id") or ""),
                "upperTexId": str(info.get("upper_tex_id") or ""),
                "lowerTexId": str(info.get("lower_tex_id") or ""),
                "color": info.get("color"),
                "heightM": float(info.get("height_m") or 1.80),
            }
            self.revision += 1

    def stats(self) -> dict[str, Any]:
        with self._lock:
            avatar_objs = sum(1 for o in self.objects.values() if o.get("pcode") == PCODE_AVATAR)
            return {
                "revision": self.revision,
                "waterHeight": round(self.water_height, 2),
                "timeDilation": round(self.time_dilation, 3),
                "objectCount": len(self.objects),
                "avatarCount": max(len(self.coarse_avatars), avatar_objs),
                "layerPackets": self.layer_packets,
            }

    def snapshot(self, self_pos: tuple[float, float, float] = (128.0, 128.0, 25.0), *,
                 max_objects: int = 200, max_distance: float = 96.0,
                 adblock: bool = True) -> dict[str, Any]:
        """Return a prioritized, mobile-safe JSON snapshot of the live SL region."""
        cap = max(1, min(int(max_objects), 600))
        max_dist = max(8.0, min(float(max_distance), 256.0))
        with self._lock:
            total = len(self.objects)
            filtered_out = 0
            ranked: list[tuple[float, float, dict[str, Any]]] = []
            def resolve_world_pose(obj: dict[str, Any]) -> tuple[tuple[float, float, float], tuple[float, float, float, float]] | None:
                pos = obj.get("position", (0.0, 0.0, 0.0))
                rot = obj.get("rotation", (0.0, 0.0, 0.0, 1.0))
                pid = int(obj.get("parent_id", 0))
                if pid == 0:
                    return pos, rot
                # Walk up parent chain (max depth 4, cycle-safe)
                seen = {int(obj["local_id"])}
                cur_pos, cur_rot = pos, rot
                depth = 0
                while pid != 0 and depth < 4:
                    if pid in seen:
                        return None
                    seen.add(pid)
                    parent = self.objects.get(pid)
                    if parent is None:
                        return None
                    p_pos = parent.get("position", (0.0, 0.0, 0.0))
                    p_rot = parent.get("rotation", (0.0, 0.0, 0.0, 1.0))
                    rotated = quat_rotate_vec(p_rot, cur_pos)
                    cur_pos = (p_pos[0] + rotated[0], p_pos[1] + rotated[1], p_pos[2] + rotated[2])
                    cur_rot = quat_mul(p_rot, cur_rot)
                    pid = int(parent.get("parent_id", 0))
                    depth += 1
                return cur_pos, cur_rot

            for o in self.objects.values():
                if adblock and is_adblock_clutter(o):
                    filtered_out += 1
                    continue
                pose = resolve_world_pose(o)
                if pose is None:
                    continue
                pos, rot = pose
                dist = _dist3(pos, self_pos)
                if dist > max_dist and o.get("pcode") != PCODE_AVATAR:
                    continue
                tier, weight = classify_priority(o, dist)
                score = weight / max(1.0, dist * 0.25)
                scale = o.get("scale", (1.0, 1.0, 1.0))
                ranked.append((-score, dist, {
                    "localId": int(o["local_id"]),
                    "fullId": o.get("full_id", ""),
                    "pcode": int(o.get("pcode", PCODE_PRIM)),
                    "isAvatar": int(o.get("pcode", PCODE_PRIM)) == PCODE_AVATAR,
                    "clickAction": int(o.get("click_action", 0)),
                    "priority": tier,
                    "distance": round(dist, 2),
                    "position": [round(float(pos[0]), 3), round(float(pos[1]), 3), round(float(pos[2]), 3)],
                    "scale": [round(float(scale[0]), 3), round(float(scale[1]), 3), round(float(scale[2]), 3)],
                    "rotation": [round(float(rot[0]), 4), round(float(rot[1]), 4),
                                 round(float(rot[2]), 4), round(float(rot[3]), 4)],
                    "text": o.get("text", ""),
                    "name": o.get("name", ""),
                    "textureId": o.get("texture_id", ""),
                    "color": o.get("color"),
                    "meshId": o.get("mesh_id", ""),
                    **({
                        "pose": self.avatar_animations.get(str(o.get("full_id", "")).lower(), {}).get("pose", "stand"),
                        "appearance": self.avatar_appearances.get(str(o.get("full_id", "")).lower()),
                    } if int(o.get("pcode", PCODE_PRIM)) == PCODE_AVATAR else {}),
                }))
            ranked.sort(key=lambda item: (item[0], item[1]))
            selected = [item[2] for item in ranked[:cap]]
            return {
                "ok": True,
                "revision": self.revision,
                "waterHeight": round(self.water_height, 2),
                "timeDilation": round(self.time_dilation, 3),
                "totalObjects": total,
                "filteredOut": filtered_out,
                "adblock": bool(adblock),
                "maxDistance": max_dist,
                "layerPackets": self.layer_packets,
                "avatars": list(self.coarse_avatars),
                "objects": selected,
            }
