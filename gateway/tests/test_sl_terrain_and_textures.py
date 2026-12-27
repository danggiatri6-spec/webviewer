"""Unit and HTTP integration tests for SL LayerData terrain decoding & GetTexture J2K->WebP pipeline."""
from __future__ import annotations

import io
import json
import struct
import tempfile
import threading
import time
import unittest
import urllib.request
import uuid
from pathlib import Path

from PIL import Image

from gateway.sl_login_gateway import make_server
from gateway.sl_region import (
    MSG_AGENT_MOVEMENT_COMPLETE,
    MSG_COMPLETE_AGENT_MOVEMENT,
    MSG_LAYER_DATA,
    MSG_LOGOUT_REPLY,
    MSG_LOGOUT_REQUEST,
    MSG_PACKET_ACK,
    MSG_REGION_HANDSHAKE,
    MSG_USE_CIRCUIT_CODE,
    SlRegionClient,
    WireWriter,
    build_packet,
    parse_packet,
)
from gateway.sl_terrain import (
    END_OF_PATCHES,
    LAYER_TYPE_LAND,
    PATCH_SIZE,
    BitWriter,
    SlTerrainGrid,
    parse_layer_data,
)
from gateway.sl_textures import SlTexturePipeline, validate_texture_id


def _make_layer_data_payload(patches: list[tuple[int, int, float, int, int]]) -> bytes:
    """Build a valid SL LayerData (0x4C Land) UDP payload.

    Each patch tuple is (patch_x, patch_y, dc_offset, height_range, dc_coeff).
    """
    bw = BitWriter()
    for px, py, dc_offset, height_range, dc_coeff in patches:
        # quant_wbits: quant_bits = 10 -> (8 << 4), word_bits = 8 -> 6 => 0x86
        bw.write_bits(0x86, 8)
        bw.write_bytes(struct.pack("<f", float(dc_offset)))
        bw.write_bytes(struct.pack("<H", int(height_range)))
        bw.write_bits(((px & 0x1F) << 5) | (py & 0x1F), 10)
        if dc_coeff != 0:
            bw.write_bit(1)  # non-zero
            bw.write_bit(1)  # not EOB
            bw.write_bit(1 if dc_coeff < 0 else 0)
            bw.write_bits(abs(dc_coeff), 8)
        else:
            bw.write_bit(0)
        # EOB for remaining 255 coefficients: 1 followed by 0
        bw.write_bit(1)
        bw.write_bit(0)
    bw.write_bits(END_OF_PATCHES, 8)

    group_hdr = struct.pack("<HBB", 264, PATCH_SIZE, LAYER_TYPE_LAND)
    data = group_hdr + bw.bytes()
    return WireWriter().u8(LAYER_TYPE_LAND).var2(data).bytes()


def _make_sample_jp2_bytes(size: tuple[int, int] = (1024, 1024)) -> bytes:
    img = Image.new("RGB", size, (48, 132, 210))
    buf = io.BytesIO()
    img.save(buf, format="JPEG2000")
    return buf.getvalue()


class SlTerrainTests(unittest.TestCase):
    def test_decode_layer_data_and_downsample(self) -> None:
        payload = _make_layer_data_payload([
            (0, 0, 24.5, 16, 0),
            (3, 4, 32.0, 20, 4),
        ])
        parsed = parse_layer_data(payload)
        self.assertEqual(parsed["layerType"], LAYER_TYPE_LAND)
        self.assertEqual(len(parsed["patches"]), 2)
        p0, p1 = parsed["patches"]
        self.assertEqual((p0["patchX"], p0["patchY"]), (0, 0))
        self.assertAlmostEqual(p0["heights"][0], 24.5, places=2)
        self.assertEqual((p1["patchX"], p1["patchY"]), (3, 4))
        self.assertGreater(p1["heights"][0], 32.0)

        grid = SlTerrainGrid(water_height=20.0)
        applied = grid.apply_layer_data(parsed)
        self.assertEqual(applied, 2)
        snap = grid.snapshot(step=4)
        self.assertEqual(snap["gridSize"], 64)
        self.assertEqual(len(snap["heights"]), 64 * 64)
        self.assertEqual(snap["patchesDecoded"], 2)
        self.assertAlmostEqual(snap["heights"][0], 24.5, places=1)


class SlTexturePipelineTests(unittest.TestCase):
    def test_j2k_to_webp_downscale_and_cache(self) -> None:
        jp2 = _make_sample_jp2_bytes((1024, 1024))
        calls = []

        def fake_get(url: str, timeout: float) -> bytes:
            calls.append(url)
            return jp2

        tex_id = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as td:
            pipe = SlTexturePipeline(cache_dir=td, http_get=fake_get)
            webp1, hdrs1 = pipe.fetch_webp("https://sim.example/cap/gettex", tex_id, tier="P3")
            self.assertEqual(hdrs1["X-SL-Texture-Cache"], "miss")
            self.assertEqual(hdrs1["X-SL-Texture-Tier"], "P3")
            self.assertEqual(len(calls), 1)
            self.assertIn(tex_id, calls[0])

            # Verify valid WebP downscaled to <= 256x256
            with Image.open(io.BytesIO(webp1)) as out_img:
                self.assertEqual(out_img.format, "WEBP")
                self.assertLessEqual(max(out_img.size), 256)

            # Verify disk cache file exists under tex/<uuid>_256.webp
            disk_file = Path(td) / "tex" / f"{tex_id}_256.webp"
            self.assertTrue(disk_file.is_file())

            # Second fetch hits memory cache (no second HTTP call)
            webp2, hdrs2 = pipe.fetch_webp("https://sim.example/cap/gettex", tex_id, tier="P3")
            self.assertEqual(hdrs2["X-SL-Texture-Cache"], "hit")
            self.assertEqual(webp1, webp2)
            self.assertEqual(len(calls), 1)

    def test_rejects_invalid_texture_uuid(self) -> None:
        with self.assertRaises(ValueError):
            validate_texture_id("../../etc/passwd")


class _FakeTerrainSocket:
    def __init__(self, agent_id: str, session_id: str) -> None:
        self.agent_id = agent_id
        self.session_id = session_id
        self.inbox: list[bytes] = []
        self._seq = 20

    def settimeout(self, t) -> None:
        pass

    def gettimeout(self):
        return 0.1

    def connect(self, addr) -> None:
        pass

    def close(self) -> None:
        pass

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def send(self, raw: bytes) -> int:
        p = parse_packet(raw)
        if p["id"] == MSG_USE_CIRCUIT_CODE:
            self.inbox.append(build_packet(self._next_seq(), MSG_PACKET_ACK, WireWriter().u8(1).u32(p["seq"]).bytes()))
            hs = WireWriter()
            hs.u32(0).u8(13).string1("Halosaur").uuid(str(uuid.UUID(int=1))).u8(0)
            hs.f32(20.0).f32(1.0).uuid(str(uuid.UUID(int=2)))
            for _ in range(8):
                hs.uuid(str(uuid.UUID(int=0)))
            for _ in range(8):
                hs.f32(10.0)
            hs.uuid(str(uuid.UUID(int=3))).raw(struct.pack("<ii", 1, 1))
            hs.string1("colo").string1("sku").string1("Main")
            self.inbox.append(build_packet(self._next_seq(), MSG_REGION_HANDSHAKE, hs.bytes(), reliable=True))
        elif p["id"] == MSG_COMPLETE_AGENT_MOVEMENT:
            amc = WireWriter()
            amc.uuid(self.agent_id).uuid(self.session_id)
            amc.vec3((128.0, 128.0, 25.0)).vec3((1.0, 0.0, 0.0))
            amc.u64(1243547651288064).u32(1).var2(b"Second Life Server Test\x00")
            self.inbox.append(build_packet(self._next_seq(), MSG_AGENT_MOVEMENT_COMPLETE, amc.bytes(), reliable=True))
            # Push a real LayerData terrain packet
            ld = _make_layer_data_payload([(0, 0, 28.0, 12, 0)])
            self.inbox.append(build_packet(self._next_seq(), MSG_LAYER_DATA, ld))
        elif p["id"] == MSG_LOGOUT_REQUEST:
            self.inbox.append(build_packet(self._next_seq(), MSG_LOGOUT_REPLY, WireWriter().uuid(self.agent_id).uuid(self.session_id).bytes()))
        return len(raw)

    def recvfrom(self, n: int):
        if self.inbox:
            return self.inbox.pop(0), ("127.0.0.1", 13000)
        import socket
        raise socket.timeout()


class TerrainTextureGatewayTests(unittest.TestCase):
    def test_terrain_and_texture_endpoints(self) -> None:
        aid, sid = str(uuid.uuid4()), str(uuid.uuid4())
        fake_sock = _FakeTerrainSocket(aid, sid)
        jp2 = _make_sample_jp2_bytes((512, 512))
        tex_pipe = SlTexturePipeline(http_get=lambda url, t: jp2)

        def fake_http_post(url, body, timeout):
            return {
                "status": "Complete",
                "responses": {
                    "login": "true",
                    "agent_id": aid,
                    "session_id": sid,
                    "secure_session_id": str(uuid.uuid4()),
                    "circuit_code": 77,
                    "sim_ip": "127.0.0.1",
                    "sim_port": 13000,
                    "region_x": 256000,
                    "region_y": 256000,
                    "seed_capability": "https://sim.example/cap/seed",
                    "display_name": "Terrain Tester",
                },
            }

        srv = make_server(
            "127.0.0.1", 0,
            http_post=fake_http_post,
            region_client_factory=lambda rec, **kw: SlRegionClient(rec, socket_factory=lambda *a, **k: fake_sock, **kw),
            caps_fetcher=lambda seed, names, timeout=5: {"GetTexture": "https://sim.example/cap/secret-tex"},
            texture_pipeline=tex_pipe,
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            def req_json(method: str, path: str, body=None):
                data = json.dumps(body).encode("utf-8") if body is not None else None
                hdrs = {"Content-Type": "application/json"} if data is not None else {}
                r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=hdrs, method=method)
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            _, login = req_json("POST", "/sl/login", {"username": "tester", "password": "pw"})
            ws_tok = login["webSession"]
            _, entered = req_json("POST", "/sl/enter", {"webSession": ws_tok})
            self.assertTrue(entered["entered"])

            deadline = time.time() + 2.0
            terrain = {}
            while time.time() < deadline:
                _, terrain = req_json("GET", f"/sl/world/terrain?webSession={ws_tok}&step=4")
                if terrain.get("patchesDecoded", 0) > 0:
                    break
                time.sleep(0.05)
            self.assertEqual(terrain["patchesDecoded"], 1)
            self.assertEqual(terrain["gridSize"], 64)
            self.assertAlmostEqual(terrain["heights"][0], 28.0, places=1)

            # Fetch transcoded WebP texture through gateway
            tex_id = str(uuid.uuid4())
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/sl/texture?webSession={ws_tok}&id={tex_id}&tier=P4",
                timeout=5,
            ) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "image/webp")
                self.assertEqual(resp.headers.get("X-SL-Texture-Tier"), "P4")
                raw_webp = resp.read()
            with Image.open(io.BytesIO(raw_webp)) as out_img:
                self.assertEqual(out_img.format, "WEBP")
                self.assertLessEqual(max(out_img.size), 128)

            req_json("POST", "/sl/logout", {"webSession": ws_tok})
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
