#!/usr/bin/env python3
"""Export a static web bundle for InRealm WebViewer standalone mode.

The bundle lets the three.js front-end run with NO PC / C++ process: a plain
static file server (or any static host) serves web/, the front-end finds no
/api/session, and falls back to ./scenes/<name>/scene.json + LocalHost.js
(in-browser simulation of the same webviewer-player/1 rules).

What it does:
  1. Starts the compiled webviewer-host on the scene pack (loopback, random
     port) and snapshots /api/session + /api/scene, so the exported JSON is
     exactly what the authoritative C++ host would serve (models, bounds,
     interactions, layers, water, environment).
  2. Decodes terrain/heightmap.png from the .inrealm pack into a normalized
     float grid (`heights`, row-major, same indexing as the C++ SceneRuntime)
     used by LocalHost.groundZAt().
  3. Copies the referenced pack assets next to scene.json, preserving their
     pack-relative paths (terrain/*.png, assets/models/*.glb, ...).

Usage:
  python3 tools/export_web_bundle.py --pack demo/coastal-demo.inrealm \
      --host-bin build/native/webviewer-host --out web/scenes/coastal
Pure Python standard library.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
import zlib

PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def decode_png(data: bytes):
    """Minimal 8-bit non-interlaced PNG decoder (grayscale / RGB / RGBA / gray+alpha)."""
    if data[:8] != PNG_SIG:
        raise ValueError("not a PNG")
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat = bytearray()
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _comp, _flt, interlace = struct.unpack(">IIBBBBB", chunk)
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    if bit_depth != 8 or interlace != 0:
        raise ValueError(f"unsupported PNG (bit_depth={bit_depth}, interlace={interlace})")
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color_type)
    if channels is None:
        raise ValueError(f"unsupported PNG color type {color_type}")
    raw = zlib.decompress(bytes(idat))
    stride = width * channels
    rows = []
    prev = bytearray(stride)
    off = 0
    for _y in range(height):
        flt = raw[off]
        off += 1
        line = bytearray(raw[off:off + stride])
        off += stride
        if flt == 1:
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif flt == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif flt == 3:
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif flt == 4:
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                line[i] = (line[i] + _paeth(a, b, c)) & 0xFF
        elif flt != 0:
            raise ValueError(f"bad PNG filter {flt}")
        rows.append(line)
        prev = line
    return width, height, channels, rows


def snapshot_host(host_bin: str, pack: str, interactions: str | None):
    """Run webviewer-host on a random loopback port and read its REST snapshot."""
    tmp_lib = tempfile.mkdtemp(prefix="wv-export-lib-")
    cmd = [host_bin, "--pack", pack, "--web-root", "web", "--library", tmp_lib, "--port", "0"]
    if interactions:
        cmd += ["--interactions", interactions]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        port = None
        deadline = time.time() + 15
        while time.time() < deadline:
            line = proc.stdout.readline()
            if not line:
                if proc.poll() is not None:
                    break
                continue
            sys.stdout.write("  host: " + line if line.endswith("\n") else "  host: " + line + "\n")
            if "listening on http://" in line:
                # http://HOST:PORT
                port = int(line.split("listening on http://", 1)[1].split()[0].rsplit(":", 1)[1])
                break
        if port is None:
            raise RuntimeError("webviewer-host did not report a listening port")
        base = f"http://127.0.0.1:{port}"
        session = json.load(urllib.request.urlopen(base + "/api/session", timeout=10))
        scene = json.load(urllib.request.urlopen(base + "/api/scene", timeout=10))
        try:
            from urllib.parse import urlparse
            _ = urlparse(base)
        except Exception:
            pass
        return session, scene
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmp_lib, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Export an InRealm WebViewer standalone web bundle")
    ap.add_argument("--pack", required=True, help="path to the .inrealm scene pack")
    ap.add_argument("--interactions", default="", help="optional interactions sidecar JSON")
    ap.add_argument("--host-bin", default="build/native/webviewer-host", help="webviewer-host binary")
    ap.add_argument("--out", required=True, help="output directory (e.g. web/scenes/coastal)")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    print(f"[1/4] snapshot host state for {args.pack}")
    session, scene = snapshot_host(args.host_bin, args.pack, args.interactions or None)

    print("[2/4] copy referenced assets")
    referenced = set()
    world = scene.get("world", {})
    terrain = world.get("terrain", {})
    for key in ("heightmap", "splatmap"):
        if terrain.get(key):
            referenced.add(terrain[key])
    env = scene.get("environment", {})
    if env.get("equirect") and env.get("image"):
        referenced.add(env["image"])
    for m in scene.get("models", []):
        if m.get("asset"):
            referenced.add(m["asset"])
    water = scene.get("water", {})
    if water.get("present") and water.get("configPath"):
        referenced.add(water["configPath"])

    heights = None
    terrain = world.get("terrain") or {}
    with zipfile.ZipFile(args.pack, "r") as zf:
        names = set(zf.namelist())
        for rel in sorted(referenced):
            if rel not in names:
                raise RuntimeError(f"pack asset referenced by /api/scene but missing in pack: {rel}")
            dst = os.path.join(args.out, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with zf.open(rel) as src, open(dst, "wb") as out:
                shutil.copyfileobj(src, out)
            print(f"  copied {rel} ({os.path.getsize(dst)} bytes)")
        if world.get("hasTerrain") and terrain.get("heightmap"):
            print("[3/4] decode heightmap grid")
            w, h, ch, rows = decode_png(zf.read(terrain["heightmap"]))
            grid = terrain.get("grid") or [w, h]
            if [w, h] != list(grid):
                raise RuntimeError(f"heightmap {w}x{h} does not match scene grid {grid}")
            heights = [round(rows[y][x * ch] / 255.0, 5) for y in range(h) for x in range(w)]
            print(f"  heights: {w}x{h} = {len(heights)} samples")
        else:
            print("[3/4] scene has no terrain heightmap; skipping heights")
        # keep a copy of the interactions sidecar next to the bundle for inspection
        if args.interactions and os.path.isfile(args.interactions):
            shutil.copyfile(args.interactions, os.path.join(args.out, os.path.basename(args.interactions)))

    # WASM shared core inputs: the pack itself + the interactions sidecar.
    pack_dst_name = "pack.inrealm"
    shutil.copyfile(args.pack, os.path.join(args.out, pack_dst_name))
    sidecar_src = args.interactions
    if not sidecar_src:
        auto = os.path.splitext(args.pack)[0] + ".interactions.json"
        if os.path.isfile(auto):
            sidecar_src = auto
    sidecar_name = ""
    if sidecar_src and os.path.isfile(sidecar_src):
        sidecar_name = os.path.basename(sidecar_src)
        shutil.copyfile(sidecar_src, os.path.join(args.out, sidecar_name))
    print(f"  copied {pack_dst_name} ({os.path.getsize(os.path.join(args.out, pack_dst_name))} bytes)"
          + (f" + {sidecar_name}" if sidecar_name else ""))

    bundle = {
        "protocol": "webviewer-player/1",
        "bundleVersion": 2,
        "wasm": {"core": "../../wasm/wvcore.js", "pack": pack_dst_name, "interactions": sidecar_name},
        "sourcePack": os.path.basename(args.pack),
        "exportedBy": "tools/export_web_bundle.py",
        "note": "Static snapshot for standalone (no-host) local mode. Wallet balance is local/sandbox.",
        "session": session,
        "scene": scene,
        "heights": heights,
    }
    out_path = os.path.join(args.out, "scene.json")
    print(f"[4/4] write {out_path}")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(bundle, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    print(f"done: {out_path} ({os.path.getsize(out_path)} bytes), models={len(scene.get('models', []))}, "
          f"touchables={len((scene.get('interactions') or {}).get('touchables', []))}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)