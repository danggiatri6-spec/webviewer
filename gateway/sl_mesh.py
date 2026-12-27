"""Second Life GetMesh/GetMesh2 CAPS fetcher & LLMesh binary LOD decoder (stdlib only).

Decodes Second Life LLMesh assets (official viewer `llmodel.cpp` format):
  - Binary LLSD header map containing LOD byte offsets & sizes:
      `high_lod`, `medium_lod`, `low_lod`, `lowest_lod`
  - Zlib-compressed LOD block -> binary LLSD array of submesh face maps:
      `Position` (packed U16 triples) + `PositionDomain` (`Min`/`Max`),
      `TexCoord0` (packed U16 pairs) + `TexCoord0Domain`,
      `TriangleList` (packed U16 vertex indices).
  - Selects mobile-friendly LOD automatically by priority tier (P0..P4) and
    caches decoded compact JSON geometry in memory LRU + optional disk dir.
"""
from __future__ import annotations

import json
import os
import re
import struct
import threading
import urllib.request
import uuid
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
MAX_RAW_MESH_BYTES = 12 * 1024 * 1024

# Preferred LOD fallback chain per mobile priority tier
TIER_LOD_PREFERENCE: dict[str, tuple[str, ...]] = {
    "P0": ("medium_lod", "high_lod", "low_lod", "lowest_lod"),
    "P1": ("medium_lod", "low_lod", "high_lod", "lowest_lod"),
    "P2": ("low_lod", "medium_lod", "lowest_lod", "high_lod"),
    "P3": ("lowest_lod", "low_lod", "medium_lod", "high_lod"),
    "P4": ("lowest_lod", "low_lod", "medium_lod", "high_lod"),
}


class SlMeshError(RuntimeError):
    pass


# ---- Minimal Binary LLSD Decoder/Encoder (SL LLSD binary notation) ----

def _decode_llsd_binary_at(data: bytes, pos: int) -> tuple[Any, int]:
    if pos >= len(data):
        raise ValueError("unexpected EOF in binary LLSD")
    tag = data[pos]
    pos += 1
    if tag == ord("!"):
        return None, pos
    if tag == ord("1"):
        return True, pos
    if tag == ord("0"):
        return False, pos
    if tag == ord("i"):
        val = struct.unpack_from(">i", data, pos)[0]
        return val, pos + 4
    if tag == ord("r"):
        val = struct.unpack_from(">d", data, pos)[0]
        return val, pos + 8
    if tag == ord("u"):
        return str(uuid.UUID(bytes=data[pos:pos + 16])), pos + 16
    if tag == ord("d"):
        val = struct.unpack_from(">d", data, pos)[0]
        return val, pos + 8
    if tag in (ord("s"), ord("l"), ord("k")):
        n = struct.unpack_from(">I", data, pos)[0]
        pos += 4
        return data[pos:pos + n].decode("utf-8", errors="replace"), pos + n
    if tag == ord("b"):
        n = struct.unpack_from(">I", data, pos)[0]
        pos += 4
        return data[pos:pos + n], pos + n
    if tag == ord("["):
        count = struct.unpack_from(">I", data, pos)[0]
        pos += 4
        arr = []
        for _ in range(count):
            item, pos = _decode_llsd_binary_at(data, pos)
            arr.append(item)
        if pos < len(data) and data[pos] == ord("]"):
            pos += 1
        return arr, pos
    if tag == ord("{"):
        count = struct.unpack_from(">I", data, pos)[0]
        pos += 4
        mp: dict[str, Any] = {}
        for _ in range(count):
            if pos >= len(data) or data[pos] != ord("k"):
                raise ValueError(f"expected map key 'k' at {pos}")
            key, pos = _decode_llsd_binary_at(data, pos)
            val, pos = _decode_llsd_binary_at(data, pos)
            mp[str(key)] = val
        if pos < len(data) and data[pos] == ord("}"):
            pos += 1
        return mp, pos
    raise ValueError(f"unsupported binary LLSD tag 0x{tag:02x} at {pos - 1}")


def decode_llsd_binary(data: bytes) -> tuple[Any, int]:
    """Decode one binary LLSD value starting at byte 0 (skipping optional header)."""
    pos = 0
    prefix = b"<? llsd/binary ?>\n"
    if data.startswith(prefix):
        pos = len(prefix)
    return _decode_llsd_binary_at(data, pos)


def encode_llsd_binary(obj: Any) -> bytes:
    """Encode Python object into SL binary LLSD (used in tests & roundtrips)."""
    if obj is None:
        return b"!"
    if isinstance(obj, bool):
        return b"1" if obj else b"0"
    if isinstance(obj, int):
        return b"i" + struct.pack(">i", obj)
    if isinstance(obj, float):
        return b"r" + struct.pack(">d", obj)
    if isinstance(obj, (bytes, bytearray)):
        raw = bytes(obj)
        return b"b" + struct.pack(">I", len(raw)) + raw
    if isinstance(obj, str):
        raw = obj.encode("utf-8")
        return b"s" + struct.pack(">I", len(raw)) + raw
    if isinstance(obj, (list, tuple)):
        out = bytearray(b"[" + struct.pack(">I", len(obj)))
        for item in obj:
            out.extend(encode_llsd_binary(item))
        out.append(ord("]"))
        return bytes(out)
    if isinstance(obj, dict):
        out = bytearray(b"{" + struct.pack(">I", len(obj)))
        for k, v in obj.items():
            kb = str(k).encode("utf-8")
            out.extend(b"k" + struct.pack(">I", len(kb)) + kb)
            out.extend(encode_llsd_binary(v))
        out.append(ord("}"))
        return bytes(out)
    raise TypeError(f"unsupported binary LLSD type: {type(obj).__name__}")


def _dequantize_vec3_list(raw: bytes, domain_min: list[float], domain_max: list[float]) -> list[float]:
    n_verts = len(raw) // 6
    out: list[float] = []
    dx = domain_max[0] - domain_min[0]
    dy = domain_max[1] - domain_min[1]
    dz = domain_max[2] - domain_min[2]
    inv = 1.0 / 65535.0
    for i in range(n_verts):
        qx, qy, qz = struct.unpack_from("<3H", raw, i * 6)
        out.append(round(domain_min[0] + qx * inv * dx, 4))
        out.append(round(domain_min[1] + qy * inv * dy, 4))
        out.append(round(domain_min[2] + qz * inv * dz, 4))
    return out


def _dequantize_uv_list(raw: bytes, domain_min: list[float], domain_max: list[float]) -> list[float]:
    n_verts = len(raw) // 4
    out: list[float] = []
    du = domain_max[0] - domain_min[0]
    dv = domain_max[1] - domain_min[1]
    inv = 1.0 / 65535.0
    for i in range(n_verts):
        qu, qv = struct.unpack_from("<2H", raw, i * 4)
        out.append(round(domain_min[0] + qu * inv * du, 4))
        out.append(round(domain_min[1] + qv * inv * dv, 4))
    return out


def decode_llmesh_lod(raw_mesh: bytes, *, tier: str = "P2") -> dict[str, Any]:
    """Parse an LLMesh binary asset and return the chosen LOD's lightweight geometry."""
    header, header_end = decode_llsd_binary(raw_mesh)
    if not isinstance(header, dict):
        raise SlMeshError("mesh_header_not_map")

    prefs = TIER_LOD_PREFERENCE.get(tier, TIER_LOD_PREFERENCE["P2"])
    chosen_lod = ""
    lod_meta = None
    for candidate in prefs:
        entry = header.get(candidate)
        if isinstance(entry, dict) and "offset" in entry and "size" in entry:
            chosen_lod = candidate
            lod_meta = entry
            break
    if not chosen_lod or lod_meta is None:
        raise SlMeshError("no_supported_lod_in_mesh")

    start = header_end + int(lod_meta["offset"])
    size = int(lod_meta["size"])
    if start < header_end or start + size > len(raw_mesh):
        raise SlMeshError("lod_slice_out_of_bounds")

    compressed = raw_mesh[start:start + size]
    try:
        decompressed = zlib.decompress(compressed)
    except zlib.error as exc:
        raise SlMeshError("lod_zlib_corrupt") from exc

    submeshes, _ = decode_llsd_binary(decompressed)
    if not isinstance(submeshes, list):
        raise SlMeshError("lod_submeshes_not_list")

    faces: list[dict[str, Any]] = []
    total_tris = 0
    for sm in submeshes:
        if not isinstance(sm, dict) or sm.get("NoGeometry"):
            continue
        pos_raw = sm.get("Position")
        tri_raw = sm.get("TriangleList")
        if not isinstance(pos_raw, (bytes, bytearray)) or not isinstance(tri_raw, (bytes, bytearray)):
            continue
        pdom = sm.get("PositionDomain") if isinstance(sm.get("PositionDomain"), dict) else {}
        pmin = pdom.get("Min") if isinstance(pdom.get("Min"), list) and len(pdom["Min"]) == 3 else [-0.5, -0.5, -0.5]
        pmax = pdom.get("Max") if isinstance(pdom.get("Max"), list) and len(pdom["Max"]) == 3 else [0.5, 0.5, 0.5]
        positions = _dequantize_vec3_list(bytes(pos_raw), [float(x) for x in pmin], [float(x) for x in pmax])

        n_idx = len(tri_raw) // 2
        indices = list(struct.unpack_from(f"<{n_idx}H", tri_raw, 0))
        total_tris += n_idx // 3

        uvs: list[float] = []
        uv_raw = sm.get("TexCoord0")
        if isinstance(uv_raw, (bytes, bytearray)) and len(uv_raw) >= 4:
            udom = sm.get("TexCoord0Domain") if isinstance(sm.get("TexCoord0Domain"), dict) else {}
            umin = udom.get("Min") if isinstance(udom.get("Min"), list) and len(udom["Min"]) == 2 else [0.0, 0.0]
            umax = udom.get("Max") if isinstance(udom.get("Max"), list) and len(udom["Max"]) == 2 else [1.0, 1.0]
            uvs = _dequantize_uv_list(bytes(uv_raw), [float(x) for x in umin], [float(x) for x in umax])

        faces.append({
            "positions": positions,
            "indices": indices,
            "uvs": uvs,
        })

    return {
        "ok": True,
        "lod": chosen_lod,
        "faceCount": len(faces),
        "triangleCount": total_tris,
        "faces": faces,
    }


def _default_mesh_get(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.ll.mesh, application/octet-stream, */*",
            "User-Agent": "WebViewerSLGateway/0.1",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(MAX_RAW_MESH_BYTES + 1)
        if len(data) > MAX_RAW_MESH_BYTES:
            raise SlMeshError("mesh_too_large")
        return data


class SlMeshPipeline:
    """Thread-safe GetMesh/GetMesh2 CAPS fetcher + LLMesh LOD decoder with LRU & disk cache."""

    def __init__(
        self,
        *,
        cache_dir: str | Path | None = None,
        mem_entries: int = 64,
        http_get: Callable[[str, float], bytes] | None = None,
        timeout: float = 12.0,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir is not None:
            (self.cache_dir / "mesh").mkdir(parents=True, exist_ok=True)
        self.mem_entries = max(8, int(mem_entries))
        self.http_get = http_get or _default_mesh_get
        self.timeout = float(timeout)
        self._lock = threading.Lock()
        self._mem: OrderedDict[str, dict[str, Any]] = OrderedDict()
        cores = os.cpu_count() or 2
        self._sem = threading.Semaphore(max(1, cores // 2))
        self.hits = 0
        self.misses = 0

    def fetch_mesh(self, caps_url: str, mesh_id: str, *, tier: str = "P2") -> dict[str, Any]:
        clean = (mesh_id or "").strip().lower()
        if not UUID_RE.match(clean):
            raise ValueError("invalid_mesh_id")
        t_key = tier if tier in TIER_LOD_PREFERENCE else "P2"
        cache_key = f"{clean}_{t_key}"

        with self._lock:
            hit = self._mem.get(cache_key)
            if hit is not None:
                self._mem.move_to_end(cache_key)
                self.hits += 1
                return {**hit, "cache": "hit"}

        if self.cache_dir is not None:
            dp = self.cache_dir / "mesh" / f"{cache_key}.json"
            if dp.is_file():
                data = json.loads(dp.read_text(encoding="utf-8"))
                self._put_mem(cache_key, data)
                with self._lock:
                    self.hits += 1
                return {**data, "cache": "hit"}

        if not caps_url:
            raise SlMeshError("get_mesh_cap_missing")
        sep = "&" if "?" in caps_url else "?"
        url = f"{caps_url}{sep}mesh_id={clean}"

        with self._lock:
            self.misses += 1
        raw = self.http_get(url, self.timeout)
        with self._sem:
            decoded = decode_llmesh_lod(raw, tier=t_key)
        decoded["meshId"] = clean
        decoded["tier"] = t_key

        self._put_mem(cache_key, decoded)
        if self.cache_dir is not None:
            dp = self.cache_dir / "mesh" / f"{cache_key}.json"
            try:
                dp.write_text(json.dumps(decoded), encoding="utf-8")
            except OSError:
                pass
        return {**decoded, "cache": "miss"}

    def _put_mem(self, key: str, val: dict[str, Any]) -> None:
        with self._lock:
            self._mem[key] = val
            self._mem.move_to_end(key)
            while len(self._mem) > self.mem_entries:
                self._mem.popitem(last=False)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"hits": self.hits, "misses": self.misses, "cachedMem": len(self._mem)}
