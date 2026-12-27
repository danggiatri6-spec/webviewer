"""Unit and HTTP integration tests for SL LLMesh LOD decoder, Sit/Stand, and Teleport."""
from __future__ import annotations

import json
import struct
import tempfile
import threading
import unittest
import urllib.request
import uuid
import zlib

from gateway.sl_login_gateway import make_server
from gateway.sl_mesh import SlMeshPipeline, decode_llmesh_lod, encode_llsd_binary
from gateway.sl_world import EXTRA_PARAM_MESH, parse_extra_params
from gateway.sl_region import (
    MSG_AGENT_MOVEMENT_COMPLETE,
    MSG_AGENT_REQUEST_SIT,
    MSG_AGENT_UPDATE,
    MSG_COMPLETE_AGENT_MOVEMENT,
    MSG_LOGOUT_REPLY,
    MSG_LOGOUT_REQUEST,
    MSG_PACKET_ACK,
    MSG_REGION_HANDSHAKE,
    MSG_TELEPORT_LOCATION_REQUEST,
    MSG_USE_CIRCUIT_CODE,
    SlRegionClient,
    WireWriter,
    build_packet,
    parse_packet,
)


def _build_sample_llmesh() -> bytes:
    """Build a valid binary LLSD LLMesh asset with low_lod and high_lod blocks."""
    # Single triangle: (0,0,0), (0.5,0,0), (0,0.5,0) quantized in [-0.5, 0.5]
    def q(v: float) -> int:
        return int(round((v + 0.5) * 65535.0))

    pos_low = struct.pack("<9H", q(0.0), q(0.0), q(0.0), q(0.5), q(0.0), q(0.0), q(0.0), q(0.5), q(0.0))
    uv_low = struct.pack("<6H", 0, 0, 65535, 0, 0, 65535)
    tri_low = struct.pack("<3H", 0, 1, 2)
    low_block = zlib.compress(encode_llsd_binary([
        {
            "Position": pos_low,
            "PositionDomain": {"Min": [-0.5, -0.5, -0.5], "Max": [0.5, 0.5, 0.5]},
            "TexCoord0": uv_low,
            "TexCoord0Domain": {"Min": [0.0, 0.0], "Max": [1.0, 1.0]},
            "TriangleList": tri_low,
        }
    ]))
    high_block = zlib.compress(encode_llsd_binary([
        {
            "Position": pos_low,
            "PositionDomain": {"Min": [-1.0, -1.0, -1.0], "Max": [1.0, 1.0, 1.0]},
            "TriangleList": tri_low,
        }
    ]))
    header = encode_llsd_binary({
        "low_lod": {"offset": 0, "size": len(low_block)},
        "high_lod": {"offset": len(low_block), "size": len(high_block)},
    })
    return header + low_block + high_block


class SlMeshAndActionsTests(unittest.TestCase):
    def test_parse_extra_params_mesh_uuid(self) -> None:
        mid = str(uuid.uuid4())
        blob = bytes([1]) + struct.pack("<HI", EXTRA_PARAM_MESH, 17) + uuid.UUID(mid).bytes + bytes([5])
        self.assertEqual(parse_extra_params(blob)["mesh_id"], mid)

    def test_decode_llmesh_lod_preference_and_cache(self) -> None:
        raw = _build_sample_llmesh()
        dec_p2 = decode_llmesh_lod(raw, tier="P2")
        self.assertEqual(dec_p2["lod"], "low_lod")
        self.assertEqual(dec_p2["triangleCount"], 1)
        self.assertEqual(len(dec_p2["faces"][0]["positions"]), 9)
        self.assertAlmostEqual(dec_p2["faces"][0]["positions"][3], 0.5, places=3)

        dec_p0 = decode_llmesh_lod(raw, tier="P0")
        self.assertEqual(dec_p0["lod"], "high_lod")

        calls = []
        mid = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as td:
            pipe = SlMeshPipeline(cache_dir=td, http_get=lambda url, t: (calls.append(url), raw)[1])
            m1 = pipe.fetch_mesh("https://sim.example/cap/getmesh2", mid, tier="P2")
            self.assertEqual(m1["cache"], "miss")
            self.assertEqual(len(calls), 1)
            m2 = pipe.fetch_mesh("https://sim.example/cap/getmesh2", mid, tier="P2")
            self.assertEqual(m2["cache"], "hit")
            self.assertEqual(len(calls), 1)

    def test_sit_stand_teleport_and_mesh_http_endpoints(self) -> None:
        aid, sid = str(uuid.uuid4()), str(uuid.uuid4())
        sent_ids: list[tuple[int, ...]] = []
        raw_mesh = _build_sample_llmesh()

        class _ActionSocket:
            def __init__(self) -> None:
                self.inbox: list[bytes] = []
                self._seq = 40

            def settimeout(self, t) -> None:
                pass

            def gettimeout(self):
                return 0.1

            def connect(self, addr) -> None:
                pass

            def close(self) -> None:
                pass

            def _next(self) -> int:
                self._seq += 1
                return self._seq

            def send(self, raw: bytes) -> int:
                p = parse_packet(raw)
                sent_ids.append(p["id"])
                if p["id"] == MSG_USE_CIRCUIT_CODE:
                    self.inbox.append(build_packet(self._next(), MSG_PACKET_ACK, WireWriter().u8(1).u32(p["seq"]).bytes()))
                    hs = WireWriter()
                    hs.u32(0).u8(13).string1("Halosaur").uuid(str(uuid.UUID(int=1))).u8(0)
                    hs.f32(20.0).f32(1.0).uuid(str(uuid.UUID(int=2)))
                    for _ in range(8):
                        hs.uuid(str(uuid.UUID(int=0)))
                    for _ in range(8):
                        hs.f32(10.0)
                    hs.uuid(str(uuid.UUID(int=3))).raw(struct.pack("<ii", 1, 1))
                    hs.string1("c").string1("s").string1("Main")
                    self.inbox.append(build_packet(self._next(), MSG_REGION_HANDSHAKE, hs.bytes(), reliable=True))
                elif p["id"] == MSG_COMPLETE_AGENT_MOVEMENT:
                    amc = WireWriter()
                    amc.uuid(aid).uuid(sid).vec3((128.0, 128.0, 25.0)).vec3((1.0, 0.0, 0.0))
                    amc.u64(1243547651288064).u32(1).var2(b"SL Test\x00")
                    self.inbox.append(build_packet(self._next(), MSG_AGENT_MOVEMENT_COMPLETE, amc.bytes(), reliable=True))
                elif p["id"] == MSG_LOGOUT_REQUEST:
                    self.inbox.append(build_packet(self._next(), MSG_LOGOUT_REPLY, WireWriter().uuid(aid).uuid(sid).bytes()))
                return len(raw)

            def recvfrom(self, n: int):
                if self.inbox:
                    return self.inbox.pop(0), ("127.0.0.1", 13000)
                import socket
                raise socket.timeout()

        sock = _ActionSocket()
        srv = make_server(
            "127.0.0.1", 0,
            http_post=lambda url, body, t: {
                "status": "Complete",
                "responses": {
                    "login": "true", "agent_id": aid, "session_id": sid,
                    "secure_session_id": str(uuid.uuid4()), "circuit_code": 99,
                    "sim_ip": "127.0.0.1", "sim_port": 13000,
                    "region_x": 256000, "region_y": 256000,
                    "seed_capability": "https://sim.example/cap/seed",
                    "display_name": "Action Tester",
                },
            },
            region_client_factory=lambda rec, **kw: SlRegionClient(rec, socket_factory=lambda *a, **k: sock, **kw),
            caps_fetcher=lambda seed, names, timeout=5: {"GetMesh2": "https://sim.example/cap/secret-mesh"},
            mesh_pipeline=SlMeshPipeline(http_get=lambda url, t: raw_mesh),
            enable_event_queue=False,
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            def req(method: str, path: str, body=None):
                data = json.dumps(body).encode("utf-8") if body is not None else None
                hdrs = {"Content-Type": "application/json"} if data is not None else {}
                r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=hdrs, method=method)
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            _, login = req("POST", "/sl/login", {"username": "tester", "password": "pw"})
            tok = login["webSession"]
            _, entered = req("POST", "/sl/enter", {"webSession": tok})
            self.assertTrue(entered["entered"])

            # Sit on seat UUID
            seat_uuid = str(uuid.uuid4())
            code, sit = req("POST", "/sl/sit", {"webSession": tok, "targetId": seat_uuid})
            self.assertEqual(code, 200)
            self.assertEqual(sit["action"], "sit")
            self.assertIn(MSG_AGENT_REQUEST_SIT, sent_ids)

            # Stand up
            code, stand = req("POST", "/sl/sit", {"webSession": tok, "stand": True})
            self.assertEqual(code, 200)
            self.assertEqual(stand["action"], "stand")
            self.assertIn(MSG_AGENT_UPDATE, sent_ids)

            # Teleport
            code, tp = req("POST", "/sl/teleport", {
                "webSession": tok, "regionHandle": 1243547651288064,
                "position": [64.0, 64.0, 30.0], "lookAt": [1.0, 0.0, 0.0],
            })
            self.assertEqual(code, 200)
            self.assertIn(MSG_TELEPORT_LOCATION_REQUEST, sent_ids)

            # Fetch decoded LLMesh
            mid = str(uuid.uuid4())
            code, mesh = req("GET", f"/sl/mesh?webSession={tok}&id={mid}&tier=P2")
            self.assertEqual(code, 200)
            self.assertEqual(mesh["lod"], "low_lod")
            self.assertEqual(mesh["triangleCount"], 1)

            req("POST", "/sl/logout", {"webSession": tok})
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
