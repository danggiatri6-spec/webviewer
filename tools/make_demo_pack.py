#!/usr/bin/env python3
"""Generate the webviewer demo Scene Pack (inrealm-scene-pack v2, .inrealm).

Pure Python standard library: builds a procedural island heightmap PNG, an
RGB splatmap PNG (R=Sand, G=Grass, B=Rock), water.json and small low-poly GLB
models (lighthouse, dock, coastal tree, a sittable bench and a tip jar), then
packs them into a ZIP with exactly the assets referenced by manifest.json.
A player-mode interaction sidecar (<output>.interactions.json) is written next
to the pack: bench = seat, tip_jar = pay target, models = touch lines.

Usage: make_demo_pack.py [output.inrealm]
"""
from __future__ import annotations

import json
import math
import struct
import sys
import zipfile
import zlib
from pathlib import Path

GRID = 129
SIZE_M = 256.0
HEIGHT_MIN = -4.0
HEIGHT_MAX = 28.0


# ---------------------------------------------------------------------------
# Terrain field (meters above Z=0, region-local anchor at 0,0,0)
# ---------------------------------------------------------------------------

def world_xy(ix: int, iy: int) -> tuple[float, float]:
    x = -SIZE_M / 2.0 + SIZE_M * ix / (GRID - 1)
    y = -SIZE_M / 2.0 + SIZE_M * iy / (GRID - 1)
    return x, y


def terrain_height(x: float, y: float) -> float:
    r2 = x * x + y * y
    r = math.sqrt(r2)
    h = 26.0 * math.exp(-r2 / (68.0 * 68.0))
    h += 5.0 * math.exp(-(((x - 30.0) ** 2 + (y + 20.0) ** 2) / (2.0 * 16.0 * 16.0)))
    h -= 3.2
    h += 1.2 * math.sin(x * 0.07) * math.cos(y * 0.06) * math.exp(-(r / 80.0) ** 2)
    # Small cove on the south-west side for the pier.
    h -= 2.2 * math.exp(-(((x + 52.0) ** 2 + (y + 52.0) ** 2) / (2.0 * 13.0 * 13.0)))
    return max(HEIGHT_MIN, min(HEIGHT_MAX, h))


def height_grid() -> list[list[float]]:
    grid: list[list[float]] = []
    for iy in range(GRID):
        row = []
        for ix in range(GRID):
            x, y = world_xy(ix, iy)
            row.append(terrain_height(x, y))
        grid.append(row)
    return grid


def ground_z(grid: list[list[float]], x: float, y: float) -> float:
    fx = (x + SIZE_M / 2.0) / SIZE_M * (GRID - 1)
    fy = (y + SIZE_M / 2.0) / SIZE_M * (GRID - 1)
    cx = max(0.0, min(GRID - 1.0, fx))
    cy = max(0.0, min(GRID - 1.0, fy))
    x0, y0 = int(math.floor(cx)), int(math.floor(cy))
    x1, y1 = min(x0 + 1, GRID - 1), min(y0 + 1, GRID - 1)
    tx, ty = cx - x0, cy - y0
    h00, h10 = grid[y0][x0], grid[y0][x1]
    h01, h11 = grid[y1][x0], grid[y1][x1]
    top = h00 + (h10 - h00) * tx
    bot = h01 + (h11 - h01) * tx
    return top + (bot - top) * ty


# ---------------------------------------------------------------------------
# PNG writers (8-bit, filter type 0)
# ---------------------------------------------------------------------------

def png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def write_png(width: int, height: int, color_type: int, rows: list[bytes]) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    raw = b"".join(b"\x00" + r for r in rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", ihdr)
        + png_chunk(b"IDAT", zlib.compress(raw, 9))
        + png_chunk(b"IEND", b"")
    )


def heightmap_png(grid: list[list[float]]) -> bytes:
    rows = []
    span = HEIGHT_MAX - HEIGHT_MIN
    for iy in range(GRID):
        row = bytearray()
        for ix in range(GRID):
            n = (grid[iy][ix] - HEIGHT_MIN) / span
            row.append(max(0, min(255, int(round(n * 255.0)))))
        rows.append(bytes(row))
    return write_png(GRID, GRID, 0, rows)


def splatmap_png(grid: list[list[float]]) -> bytes:
    span = HEIGHT_MAX - HEIGHT_MIN
    px = SIZE_M / (GRID - 1)
    rows = []
    for iy in range(GRID):
        row = bytearray()
        for ix in range(GRID):
            h = grid[iy][ix]
            n = (h - HEIGHT_MIN) / span
            xm = max(0, ix - 1)
            xp = min(GRID - 1, ix + 1)
            ym = max(0, iy - 1)
            yp = min(GRID - 1, iy + 1)
            dzdx = (grid[iy][xp] - grid[iy][xm]) / ((xp - xm) * px)
            dzdy = (grid[yp][ix] - grid[ym][ix]) / ((yp - ym) * px)
            inv = 1.0 / math.sqrt(dzdx * dzdx + dzdy * dzdy + 1.0)
            nz = inv
            slope = 1.0 - max(0.0, min(1.0, nz))
            rock = max(0.0, min(1.0, max(0.0, slope - 0.18) * 4.5 + max(0.0, n - 0.72) * 2.5))
            sand = max(0.0, min(1.0, (0.24 - n) * 5.0)) * (1.0 - rock)
            grass = max(0.0, 1.0 - rock - sand)
            total = sand + grass + rock
            if total > 1e-5:
                sand, grass, rock = sand / total, grass / total, rock / total
            else:
                sand, grass, rock = 0.0, 1.0, 0.0
            row += bytes((int(round(sand * 255)), int(round(grass * 255)), int(round(rock * 255))))
        rows.append(bytes(row))
    return write_png(GRID, GRID, 2, rows)


# ---------------------------------------------------------------------------
# Minimal GLB geometry builder (flat-shaded primitives, one material each)
# ---------------------------------------------------------------------------

class GlbBuilder:
    def __init__(self) -> None:
        self.primitives: list[tuple[list[float], list[float], list[int], list[float]]] = []

    def add(self, positions: list[tuple[float, float, float]], indices: list[int], color: tuple[float, float, float]) -> None:
        """Flat-shaded triangles: every triangle gets its own face normal."""
        p: list[float] = []
        n: list[float] = []
        idx: list[int] = []
        for t in range(0, len(indices), 3):
            a = positions[indices[t]]
            b = positions[indices[t + 1]]
            c = positions[indices[t + 2]]
            ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
            nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            nx, ny, nz = nx / ln, ny / ln, nz / ln
            base = len(p) // 3
            for v in (a, b, c):
                p.extend(v)
                n.extend((nx, ny, nz))
            idx.extend((base, base + 1, base + 2))
        self.primitives.append((p, n, idx, [color[0], color[1], color[2], 1.0]))

    def add_box(self, cx: float, cy: float, cz: float, sx: float, sy: float, sz: float, color) -> None:
        hx, hy, hz = sx / 2.0, sy / 2.0, sz / 2.0
        v = [
            (cx - hx, cy - hy, cz - hz), (cx + hx, cy - hy, cz - hz), (cx + hx, cy + hy, cz - hz), (cx - hx, cy + hy, cz - hz),
            (cx - hx, cy - hy, cz + hz), (cx + hx, cy - hy, cz + hz), (cx + hx, cy + hy, cz + hz), (cx - hx, cy + hy, cz + hz),
        ]
        quads = [
            (0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7),
        ]
        tris = []
        for a, b, c, d in quads:
            tris += [a, b, c, a, c, d]
        self.add(v, tris, color)

    def add_cylinder(self, cx: float, cy: float, z0: float, z1: float, r0: float, r1: float, segments: int, color,
                     cap_top: bool = True, cap_bottom: bool = False) -> None:
        ring0 = []
        ring1 = []
        for i in range(segments):
            a = 2.0 * math.pi * i / segments
            ring0.append((cx + r0 * math.cos(a), cy + r0 * math.sin(a), z0))
            ring1.append((cx + r1 * math.cos(a), cy + r1 * math.sin(a), z1))
        v = ring0 + ring1
        tris: list[int] = []
        for i in range(segments):
            j = (i + 1) % segments
            a0, a1, b0, b1 = i, j, segments + i, segments + j
            tris += [a0, a1, b1, a0, b1, b0]
        if cap_top and r1 > 1e-6:
            cidx = len(v)
            v.append((cx, cy, z1))
            for i in range(segments):
                tris += [segments + i, segments + (i + 1) % segments, cidx]
        if cap_bottom and r0 > 1e-6:
            cidx = len(v)
            v.append((cx, cy, z0))
            for i in range(segments):
                tris += [(i + 1) % segments, i, cidx]
        self.add(v, tris, color)

    def add_cone(self, cx: float, cy: float, z0: float, z1: float, radius: float, segments: int, color) -> None:
        v = [(cx + radius * math.cos(2.0 * math.pi * i / segments),
              cy + radius * math.sin(2.0 * math.pi * i / segments), z0) for i in range(segments)]
        v.append((cx, cy, z1))
        tris = []
        for i in range(segments):
            tris += [i, (i + 1) % segments, segments]
        tris += [i for i in reversed(range(segments))] + []  # base is open (never seen from below)
        self.add(v, tris[: segments * 3], color)

    def build(self) -> bytes:
        blob = bytearray()
        views = []
        accessors = []
        primitives = []
        materials = []

        def add_view(data: bytes, target: int) -> int:
            while len(blob) % 4 != 0:
                blob.append(0)
            off = len(blob)
            blob.extend(data)
            views.append({"buffer": 0, "byteOffset": off, "byteLength": len(data), "target": target})
            return len(views) - 1

        for p, n, idx, color in self.primitives:
            pos_bytes = struct.pack(f"<{len(p)}f", *p)
            nrm_bytes = struct.pack(f"<{len(n)}f", *n)
            idx_bytes = struct.pack(f"<{len(idx)}I", *idx)
            pv = add_view(pos_bytes, 34962)
            nv = add_view(nrm_bytes, 34962)
            iv = add_view(idx_bytes, 34963)
            xs, ys, zs = p[0::3], p[1::3], p[2::3]
            accessors.append({
                "bufferView": pv, "componentType": 5126, "count": len(p) // 3, "type": "VEC3",
                "min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)],
            })
            pos_acc = len(accessors) - 1
            accessors.append({"bufferView": nv, "componentType": 5126, "count": len(n) // 3, "type": "VEC3"})
            nrm_acc = len(accessors) - 1
            accessors.append({"bufferView": iv, "componentType": 5125, "count": len(idx), "type": "SCALAR"})
            idx_acc = len(accessors) - 1
            materials.append({"pbrMetallicRoughness": {
                "baseColorFactor": color, "metallicFactor": 0.0, "roughnessFactor": 0.85}})
            primitives.append({
                "attributes": {"POSITION": pos_acc, "NORMAL": nrm_acc},
                "indices": idx_acc, "material": len(materials) - 1, "mode": 4,
            })

        doc = {
            "asset": {"version": "2.0", "generator": "webviewer make_demo_pack.py"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [{"mesh": 0, "name": "model"}],
            "meshes": [{"primitives": primitives}],
            "materials": materials,
            "accessors": accessors,
            "bufferViews": views,
            "buffers": [{"byteLength": len(blob)}],
        }
        js = json.dumps(doc, separators=(",", ":")).encode("utf-8")
        js += b" " * ((4 - len(js) % 4) % 4)
        blob += b"\x00" * ((4 - len(blob) % 4) % 4)
        total = 12 + 8 + len(js) + 8 + len(blob)
        glb = bytearray()
        glb += b"glTF" + struct.pack("<II", 2, total)
        glb += struct.pack("<II", len(js), 0x4E4F534A) + js
        glb += struct.pack("<II", len(blob), 0x004E4942) + bytes(blob)
        return bytes(glb)


def build_lighthouse() -> bytes:
    white = (0.94, 0.93, 0.90)
    red = (0.78, 0.18, 0.16)
    dark = (0.16, 0.18, 0.22)
    glass = (0.55, 0.85, 0.95)
    g = GlbBuilder()
    g.add_cylinder(0, 0, 0.0, 3.0, 2.6, 2.45, 20, white)
    g.add_cylinder(0, 0, 3.0, 5.2, 2.45, 2.28, 20, red, cap_top=False)
    g.add_cylinder(0, 0, 5.2, 8.2, 2.28, 2.08, 20, white, cap_top=False)
    g.add_cylinder(0, 0, 8.2, 9.6, 2.08, 2.0, 20, red, cap_top=False)
    g.add_cylinder(0, 0, 9.6, 10.4, 2.75, 2.75, 20, dark)  # gallery deck
    g.add_cylinder(0, 0, 10.4, 12.4, 1.45, 1.45, 16, glass)  # lantern room
    g.add_cylinder(0, 0, 12.4, 13.0, 1.7, 1.7, 16, dark)
    g.add_cone(0, 0, 13.0, 15.2, 1.9, 16, red)
    return g.build()


def build_coastal_tree() -> bytes:
    bark = (0.42, 0.29, 0.18)
    leaf = (0.16, 0.48, 0.24)
    leaf2 = (0.20, 0.56, 0.28)
    g = GlbBuilder()
    g.add_cylinder(0, 0, 0.0, 4.2, 0.42, 0.28, 10, bark)
    g.add_cone(0, 0, 3.6, 6.4, 2.9, 10, leaf)
    g.add_cone(0, 0, 5.2, 7.8, 2.2, 10, leaf2)
    g.add_cone(0, 0, 6.8, 9.2, 1.4, 10, leaf)
    return g.build()


def build_dock() -> bytes:
    wood = (0.55, 0.40, 0.25)
    wood_dark = (0.38, 0.27, 0.16)
    g = GlbBuilder()
    # Deck runs along +Y from y=-10 .. +10, width 4, top at z=0.9.
    g.add_box(0.0, 0.0, 0.65, 4.0, 20.0, 0.5, wood)
    for y in (-9.0, -3.0, 3.0, 9.0):
        for x in (-1.7, 1.7):
            g.add_cylinder(x, y, -2.4, 1.25, 0.26, 0.26, 8, wood_dark, cap_top=True)
    return g.build()


def build_bench() -> bytes:
    """A park bench facing local -Y (backrest on the local +Y side). Seat top at z=0.56,
    so the seat hip target is the model origin + (0, 0, 0.6)."""
    wood = (0.58, 0.40, 0.22)
    wood_dark = (0.36, 0.24, 0.14)
    iron = (0.20, 0.21, 0.23)
    g = GlbBuilder()
    g.add_box(0.0, 0.0, 0.50, 2.0, 0.62, 0.12, wood)          # seat slab (top 0.56)
    g.add_box(0.0, 0.30, 0.86, 2.0, 0.08, 0.34, wood)         # backrest
    g.add_box(0.0, 0.30, 1.14, 2.0, 0.08, 0.18, wood)
    for x in (-0.82, 0.82):
        g.add_box(x, 0.0, 0.25, 0.10, 0.5, 0.5, iron)          # legs under the seat
        g.add_box(x, 0.29, 0.72, 0.08, 0.08, 0.6, iron)        # back posts
    g.add_box(0.0, 0.0, 0.42, 1.7, 0.12, 0.08, wood_dark)      # under-seat stretcher
    return g.build()


def build_tip_jar() -> bytes:
    """A small wooden tip chest with a brass lid and a slot (pay target)."""
    wood = (0.52, 0.34, 0.18)
    wood_dark = (0.34, 0.22, 0.12)
    brass = (0.86, 0.70, 0.30)
    paper = (0.95, 0.93, 0.86)
    g = GlbBuilder()
    g.add_box(0.0, 0.0, 0.38, 0.56, 0.56, 0.76, wood)          # chest body 0..0.76
    g.add_box(0.0, 0.0, 0.80, 0.62, 0.62, 0.08, brass)         # lid
    g.add_box(0.0, 0.0, 0.86, 0.30, 0.05, 0.04, wood_dark)     # coin slot
    g.add_box(0.0, -0.285, 0.50, 0.36, 0.02, 0.24, paper)      # note on the front face
    return g.build()


# ---------------------------------------------------------------------------
# Pack assembly
# ---------------------------------------------------------------------------

def find_shore_point(grid, angle_deg: float) -> tuple[float, float]:
    a = math.radians(angle_deg)
    dx, dy = math.cos(a), math.sin(a)
    r = 20.0
    while r < 126.0:
        x, y = dx * r, dy * r
        if ground_z(grid, x, y) < 0.35:
            return x, y
        r += 0.5
    return dx * 90.0, dy * 90.0


def yaw_to_quat(yaw_rad: float) -> list[float]:
    return [0.0, 0.0, math.sin(yaw_rad / 2.0), math.cos(yaw_rad / 2.0)]


def main() -> int:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "demo" / "coastal-demo.inrealm"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    grid = height_grid()
    hm_png = heightmap_png(grid)
    sm_png = splatmap_png(grid)

    water = {
        "localWaterLevelMeters": 0.0,
        "sizeMeters": [900.0, 900.0],
        "shallowColor": [0.16, 0.62, 0.66, 0.72],
        "deepColor": [0.02, 0.14, 0.30, 0.94],
        "waveAmplitude": 0.16,
        "waveFrequency": 1.25,
        "flowDirection": [1.0, 0.35],
    }

    lighthouse_glb = build_lighthouse()
    tree_glb = build_coastal_tree()
    dock_glb = build_dock()
    bench_glb = build_bench()
    tip_jar_glb = build_tip_jar()

    # Interactive props right next to the default spawn (0, 0): a bench that is
    # within sitting reach and a tip jar that is within touch/pay reach.
    bench_xy = (2.2, 0.9)
    bench_yaw = -1.19  # backrest opposite the direction the seated player faces (towards the spawn)
    tip_xy = (2.4, -1.6)

    lighthouse_xy = (16.0, 11.0)
    tree_positions = [(-26.0, 22.0), (-12.0, 36.0), (24.0, -14.0)]
    shore_angle = -140.0
    sx, sy = find_shore_point(grid, shore_angle)
    # Push the dock a little into the sea so it starts on the beach and ends over water.
    a = math.radians(shore_angle)
    dock_xy = (sx + math.cos(a) * 6.0, sy + math.sin(a) * 6.0)
    dock_yaw = a - math.pi / 2.0

    models = [
        {
            "id": "lighthouse", "name": "Lighthouse", "asset": "assets/models/lighthouse.glb",
            "position": [lighthouse_xy[0], lighthouse_xy[1], round(ground_z(grid, *lighthouse_xy) - 0.3, 3)],
            "rotation": [0.0, 0.0, 0.0, 1.0], "scale": [1.0, 1.0, 1.0],
        },
        {
            "id": "dock", "name": "Wooden Dock", "asset": "assets/models/dock.glb",
            "position": [round(dock_xy[0], 3), round(dock_xy[1], 3), 0.0],
            "rotation": yaw_to_quat(dock_yaw), "scale": [1.0, 1.0, 1.0],
        },
        {
            "id": "bench", "name": "Sea View Bench", "asset": "assets/models/bench.glb",
            "position": [bench_xy[0], bench_xy[1], round(ground_z(grid, *bench_xy) - 0.02, 3)],
            "rotation": yaw_to_quat(bench_yaw), "scale": [1.0, 1.0, 1.0],
        },
        {
            "id": "tip_jar", "name": "Tip Chest", "asset": "assets/models/tip-jar.glb",
            "position": [tip_xy[0], tip_xy[1], round(ground_z(grid, *tip_xy) - 0.02, 3)],
            "rotation": yaw_to_quat(0.6), "scale": [1.0, 1.0, 1.0],
        },
    ]
    for i, (tx, ty) in enumerate(tree_positions):
        models.append({
            "id": f"tree_{i + 1}", "name": "Coastal Tree", "asset": "assets/models/coastal-tree.glb",
            "position": [tx, ty, round(ground_z(grid, tx, ty) - 0.2, 3)],
            "rotation": yaw_to_quat(i * 1.1), "scale": [1.0, 1.0, 1.0],
        })

    manifest = {
        "format": "inrealm-scene-pack",
        "formatVersion": 2,
        "scene": {
            "id": "scene_webviewer_coast",
            "title": "WebViewer Coastal Demo",
            "description": "Procedural island (heightmap + splatmap), sea water layer, lighthouse, dock and coastal trees. Generated by tools/make_demo_pack.py.",
        },
        "environment": {
            "useSlNativeSky": True, "useSlNativeLighting": True,
            "weather": "clear", "weatherIntensity": 0.0,
        },
        "terrain": {
            "heightmap": "terrain/heightmap.png",
            "splatmap": "terrain/splatmap.png",
            "sizeMeters": [SIZE_M, SIZE_M],
            "heightRangeMeters": [HEIGHT_MIN, HEIGHT_MAX],
            "skirtDepthMeters": 8.0,
            "materials": {"sand": {"roughness": 0.88}, "grass": {"roughness": 0.82}, "rock": {"roughness": 0.92}},
            "enableLocalCollision": False,
        },
        "water": "water/water.json",
        "content": {"models": models},
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    water_bytes = (json.dumps(water, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    files = [
        ("manifest.json", manifest_bytes),
        ("terrain/heightmap.png", hm_png),
        ("terrain/splatmap.png", sm_png),
        ("water/water.json", water_bytes),
        ("assets/models/lighthouse.glb", lighthouse_glb),
        ("assets/models/dock.glb", dock_glb),
        ("assets/models/coastal-tree.glb", tree_glb),
        ("assets/models/bench.glb", bench_glb),
        ("assets/models/tip-jar.glb", tip_jar_glb),
    ]
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_STORED) as zf:
        for name, data in files:
            zi = zipfile.ZipInfo(name, date_time=(2026, 12, 27, 0, 0, 0))
            zi.external_attr = 0o100644 << 16
            zf.writestr(zi, data)

    # Player-mode interaction sidecar (the .inrealm format itself has no
    # interaction fields, so the webviewer host reads this file next to the pack).
    interactions = {
        "player": {"name": "访客"},
        "wallet": {"currency": "L$", "startingBalance": 1000},
        "models": {
            "lighthouse": {
                "label": "灯塔",
                "touch": {"say": "灯塔的镜面缓缓转动，一束光扫过海面。", "distance": 40},
            },
            "dock": {
                "label": "木栈桥",
                "touch": {"say": "木板在脚下吱呀作响，海水拍打着桥墩。", "distance": 25},
            },
            "tree_1": {"label": "海岸松", "touch": {"say": "海风穿过针叶，发出沙沙声。", "distance": 8}},
            "tree_2": {"label": "海岸松", "touch": {"say": "树皮上留着一道旧刻痕。", "distance": 8}},
            "tree_3": {"label": "海岸松", "touch": {"say": "树下很凉快。", "distance": 8}},
            "bench": {
                "label": "观海长椅",
                "touch": {"say": "长椅正对着海湾，很适合坐下来歇一会儿。", "distance": 6},
                "seat": {"id": "bench_seat", "offset": [0.0, 0.0, 0.6], "yaw": -158.0,
                         "eyeHeight": 0.85, "range": 3.0},
            },
            "tip_jar": {
                "label": "小费箱",
                "touch": {"say": "木箱上贴着字条：“沙盒 L$ 小费，谢谢支持！”", "distance": 6},
                "pay": {"label": "小费箱", "thank": "叮！小费箱收到了你投的 L$%amount，谢谢你！",
                        "presets": [5, 10, 25], "maxAmount": 500},
            },
        },
    }
    inter_path = out_path.with_suffix(".interactions.json")
    inter_bytes = (json.dumps(interactions, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    inter_path.write_bytes(inter_bytes)

    print(f"wrote {out_path} ({out_path.stat().st_size} bytes)")
    for name, data in files:
        print(f"  {name}: {len(data)} bytes")
    print(f"wrote {inter_path} ({len(inter_bytes)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())