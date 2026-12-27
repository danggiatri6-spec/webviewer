"""Second Life LayerData (Land 0x4C) 16x16 DCT patch decoder and terrain grid (stdlib only).

Matches the official Second Life viewer `llmath/llpatchcode.cpp` + `llsurface.cpp`
bit-stream layout:
  - LayerID.Type (u8): 0x4C ('L') = Land (256x256 region = 16x16 patches of 16x16)
  - LayerData.Data (var2):
      GroupHeader: stride (u16 LE), patch_size (u8 = 16), layer_type (u8)
      BitStream (MSB-first):
        repeated Patch until quant_wbits == 97 (END_OF_PATCHES):
          quant_wbits (8 bits)
          dc_offset   (32 bits, f32 LE)
          range       (16 bits, u16 LE)
          patch_ids   (10 bits: top 5 = patch_x, low 5 = patch_y)
          256 DCT coefficients in zig-zag order with zero/EOB run coding
"""
from __future__ import annotations

import math
import struct
import threading
from dataclasses import dataclass, field
from typing import Any

from .sl_region import WireReader

LAYER_TYPE_LAND = 0x4C           # 'L'
LAYER_TYPE_LAND_EXTENDED = 0x4D  # 'M'
END_OF_PATCHES = 97
PATCH_SIZE = 16
REGION_SIZE = 256
PATCHES_PER_SIDE = REGION_SIZE // PATCH_SIZE  # 16

OO_SQRT2 = 1.0 / math.sqrt(2.0)


def _build_copy_matrix_16() -> list[int]:
    """Standard SL 16x16 zig-zag scan table (build_copy_matrix in llpatchcode.cpp)."""
    out = [0] * (PATCH_SIZE * PATCH_SIZE)
    diag = False
    right = True
    i = 0
    j = 0
    count = 0
    while i < PATCH_SIZE and j < PATCH_SIZE:
        out[j * PATCH_SIZE + i] = count
        count += 1
        if not diag:
            if right:
                if i < PATCH_SIZE - 1:
                    i += 1
                else:
                    j += 1
                right = False
                diag = True
            else:
                if j < PATCH_SIZE - 1:
                    j += 1
                else:
                    i += 1
                right = True
                diag = True
        else:
            if right:
                i += 1
                j -= 1
                if i == PATCH_SIZE - 1 or j == 0:
                    diag = False
            else:
                i -= 1
                j += 1
                if j == PATCH_SIZE - 1 or i == 0:
                    diag = False
    return out


def _build_dequantize_table_16() -> list[float]:
    """Standard SL 16x16 dequantization weights (build_dequantize_table)."""
    out = [0.0] * (PATCH_SIZE * PATCH_SIZE)
    for j in range(PATCH_SIZE):
        for i in range(PATCH_SIZE):
            out[j * PATCH_SIZE + i] = 1.0 + 2.0 * (i + j)
    return out


def _build_cosine_table_16() -> list[list[float]]:
    """Precomputed cos((2*x + 1) * u * pi / (2*N)) * (1/sqrt(2) if u==0 else 1)."""
    table: list[list[float]] = []
    for x in range(PATCH_SIZE):
        row = []
        for u in range(PATCH_SIZE):
            c = math.cos((2 * x + 1) * u * math.pi / (2.0 * PATCH_SIZE))
            if u == 0:
                c *= OO_SQRT2
            row.append(c)
        table.append(row)
    return table


COPY_MATRIX_16 = _build_copy_matrix_16()
DEQUANTIZE_TABLE_16 = _build_dequantize_table_16()
COSINE_TABLE_16 = _build_cosine_table_16()


class BitReader:
    """MSB-first bit reader matching SL LLBitPack."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.byte_pos = 0
        self.bit_pos = 0  # 0..7 within current byte (MSB first)

    def remaining_bits(self) -> int:
        return (len(self.data) - self.byte_pos) * 8 - self.bit_pos

    def read_bit(self) -> int:
        if self.byte_pos >= len(self.data):
            raise ValueError("bitstream EOF")
        bit = (self.data[self.byte_pos] >> (7 - self.bit_pos)) & 1
        self.bit_pos += 1
        if self.bit_pos == 8:
            self.bit_pos = 0
            self.byte_pos += 1
        return bit

    def read_bits(self, n: int) -> int:
        val = 0
        for _ in range(n):
            val = (val << 1) | self.read_bit()
        return val

    def read_bytes_le(self, n: int) -> bytes:
        # Read n bytes bit-by-bit (each byte MSB-first as packed by LLBitPack)
        return bytes(self.read_bits(8) for _ in range(n))


class BitWriter:
    """MSB-first bit writer (useful for tests and roundtrip verification)."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._cur = 0
        self._bits = 0

    def write_bit(self, bit: int) -> None:
        self._cur = (self._cur << 1) | (1 if bit else 0)
        self._bits += 1
        if self._bits == 8:
            self._buf.append(self._cur)
            self._cur = 0
            self._bits = 0

    def write_bits(self, value: int, n: int) -> None:
        for shift in range(n - 1, -1, -1):
            self.write_bit((value >> shift) & 1)

    def write_bytes(self, raw: bytes) -> None:
        for b in raw:
            self.write_bits(b, 8)

    def bytes(self) -> bytes:
        out = bytearray(self._buf)
        if self._bits > 0:
            out.append(self._cur << (8 - self._bits))
        return bytes(out)


def _idct_16x16(coeffs_2d: list[list[float]]) -> list[float]:
    """Separable 2D inverse DCT for a 16x16 SL terrain patch."""
    scale = 2.0 / PATCH_SIZE
    # 1D IDCT along rows
    temp = [[0.0] * PATCH_SIZE for _ in range(PATCH_SIZE)]
    for v in range(PATCH_SIZE):
        row = coeffs_2d[v]
        for x in range(PATCH_SIZE):
            cos_x = COSINE_TABLE_16[x]
            s = 0.0
            for u in range(PATCH_SIZE):
                c = row[u]
                if c != 0.0:
                    s += c * cos_x[u]
            temp[v][x] = s
    # 1D IDCT along columns
    out = [0.0] * (PATCH_SIZE * PATCH_SIZE)
    for y in range(PATCH_SIZE):
        cos_y = COSINE_TABLE_16[y]
        row_off = y * PATCH_SIZE
        for x in range(PATCH_SIZE):
            s = 0.0
            for v in range(PATCH_SIZE):
                t = temp[v][x]
                if t != 0.0:
                    s += t * cos_y[v]
            out[row_off + x] = s * scale
    return out


def parse_layer_data(payload: bytes) -> dict[str, Any]:
    """Decode a Second Life LayerData UDP message (High 11, 0x0B)."""
    r = WireReader(payload)
    layer_type = r.u8()
    raw = r.var2()
    if layer_type != LAYER_TYPE_LAND or len(raw) < 5:
        return {"layerType": layer_type, "patches": []}

    stride = struct.unpack_from("<H", raw, 0)[0]
    patch_size = raw[2]
    header_type = raw[3]
    if patch_size != PATCH_SIZE or header_type != LAYER_TYPE_LAND:
        return {"layerType": layer_type, "stride": stride, "patches": []}

    br = BitReader(raw[4:])
    patches: list[dict[str, Any]] = []
    while br.remaining_bits() >= 8:
        quant_wbits = br.read_bits(8)
        if quant_wbits == END_OF_PATCHES:
            break
        if br.remaining_bits() < 32 + 16 + 10:
            break
        word_bits = (quant_wbits & 0x0F) + 2
        quant_bits = ((quant_wbits >> 4) & 0x0F) + 2

        dc_offset = struct.unpack("<f", br.read_bytes_le(4))[0]
        height_range = struct.unpack("<H", br.read_bytes_le(2))[0]
        patch_ids = br.read_bits(10)
        patch_x = (patch_ids >> 5) & 0x1F
        patch_y = patch_ids & 0x1F

        # Decode 256 quantized DCT coefficients in zig-zag order
        zz = [0] * (PATCH_SIZE * PATCH_SIZE)
        for n in range(PATCH_SIZE * PATCH_SIZE):
            if br.remaining_bits() < 1:
                break
            if br.read_bit() == 0:
                zz[n] = 0
                continue
            if br.remaining_bits() < 1:
                break
            if br.read_bit() == 0:
                break  # EOB: remaining coefficients are zero
            if br.remaining_bits() < 1 + word_bits:
                break
            neg = br.read_bit()
            mag = br.read_bits(word_bits)
            zz[n] = -mag if neg else mag

        # Un-zigzag + dequantize
        oo_q = 1.0 / float(1 << quant_bits)
        mult = float(height_range) * oo_q
        coeffs = [[0.0] * PATCH_SIZE for _ in range(PATCH_SIZE)]
        for idx in range(PATCH_SIZE * PATCH_SIZE):
            z_idx = COPY_MATRIX_16[idx]
            val = zz[z_idx]
            if val != 0:
                v = idx // PATCH_SIZE
                u = idx % PATCH_SIZE
                coeffs[v][u] = float(val) * DEQUANTIZE_TABLE_16[idx] * mult

        spatial = _idct_16x16(coeffs)
        heights = [round(dc_offset + h, 3) for h in spatial]
        if 0 <= patch_x < PATCHES_PER_SIDE and 0 <= patch_y < PATCHES_PER_SIDE:
            patches.append({
                "patchX": patch_x,
                "patchY": patch_y,
                "dcOffset": dc_offset,
                "range": height_range,
                "heights": heights,
            })

    return {"layerType": layer_type, "stride": stride, "patches": patches}


@dataclass
class SlTerrainGrid:
    """Thread-safe 256x256 SL region terrain heightfield assembled from 16x16 patches."""

    water_height: float = 20.0
    heights: list[float] = field(default_factory=lambda: [20.0] * (REGION_SIZE * REGION_SIZE))
    decoded_patches: set[tuple[int, int]] = field(default_factory=set)
    revision: int = 0
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def apply_layer_data(self, parsed: dict[str, Any]) -> int:
        patches = parsed.get("patches") or []
        if not patches:
            return 0
        with self._lock:
            for p in patches:
                px = int(p["patchX"])
                py = int(p["patchY"])
                vals = p["heights"]
                if not (0 <= px < PATCHES_PER_SIDE and 0 <= py < PATCHES_PER_SIDE):
                    continue
                if len(vals) != PATCH_SIZE * PATCH_SIZE:
                    continue
                base_x = px * PATCH_SIZE
                base_y = py * PATCH_SIZE
                for ly in range(PATCH_SIZE):
                    dst_row = (base_y + ly) * REGION_SIZE + base_x
                    src_row = ly * PATCH_SIZE
                    self.heights[dst_row:dst_row + PATCH_SIZE] = vals[src_row:src_row + PATCH_SIZE]
                self.decoded_patches.add((px, py))
            self.revision += 1
            return len(patches)

    def snapshot(self, *, step: int = 4) -> dict[str, Any]:
        """Export a mobile-friendly downsampled height grid (default 64x64 at step=4)."""
        st = max(1, min(int(step), 16))
        if REGION_SIZE % st != 0:
            st = 4
        grid_n = REGION_SIZE // st
        with self._lock:
            out: list[float] = []
            min_z = float("inf")
            max_z = float("-inf")
            for gy in range(grid_n):
                row_off = (gy * st) * REGION_SIZE
                for gx in range(grid_n):
                    h = round(float(self.heights[row_off + gx * st]), 2)
                    out.append(h)
                    if h < min_z:
                        min_z = h
                    if h > max_z:
                        max_z = h
            return {
                "ok": True,
                "revision": self.revision,
                "regionSize": REGION_SIZE,
                "gridSize": grid_n,
                "step": st,
                "patchesDecoded": len(self.decoded_patches),
                "totalPatches": PATCHES_PER_SIDE * PATCHES_PER_SIDE,
                "waterHeight": round(self.water_height, 2),
                "minZ": round(min_z, 2) if out else 0.0,
                "maxZ": round(max_z, 2) if out else 0.0,
                "heights": out,
            }
