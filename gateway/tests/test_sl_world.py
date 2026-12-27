"""Unit and HTTP-integration tests for Stage 3 SL world decoding, 3D AdBlock, chat, and control."""
from __future__ import annotations

import json
import struct
import threading
import unittest
import urllib.error
import urllib.request
import uuid

from gateway.sl_login_gateway import make_server
from gateway.sl_region import (
    MSG_AGENT_MOVEMENT_COMPLETE,
    MSG_CHAT_FROM_VIEWER,
    MSG_COARSE_LOCATION_UPDATE,
    MSG_COMPLETE_AGENT_MOVEMENT,
    MSG_IMPROVED_TERSE_UPDATE,
    MSG_KILL_OBJECT,
    MSG_LOGOUT_REPLY,
    MSG_LOGOUT_REQUEST,
    MSG_OBJECT_UPDATE,
    MSG_OBJECT_UPDATE_COMPRESSED,
    MSG_PACKET_ACK,
    MSG_REGION_HANDSHAKE,
    MSG_USE_CIRCUIT_CODE,
    RELIABLE_FLAG,
    SlRegionClient,
    WireWriter,
    build_packet,
    parse_packet,
)
from gateway.sl_world import (
    AGENT_CONTROL_AT_POS,
    COMP_FLAG_TEXT,
    PCODE_AVATAR,
    PCODE_PRIM,
    SlWorldState,
    encode_chat_from_viewer,
    parse_coarse_location_update,
    parse_improved_terse_object_update,
    parse_kill_object,
    parse_object_update,
    parse_object_update_compressed,
)


def _build_object_update_payload(objs: list[dict]) -> bytes:
    w = WireWriter()
    w.u64(1243547651288064).raw(struct.pack("<H", 65535)).u8(len(objs))
    for o in objs:
        pos = o.get("position", (128.0, 128.0, 25.0))
        vel = o.get("velocity", (0.0, 0.0, 0.0))
        blob = struct.pack("<3f3f3f3f3f", *pos, *vel, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        w.u32(o["local_id"]).u8(0).uuid(o["full_id"]).u32(1)
        w.u8(o.get("pcode", PCODE_PRIM)).u8(3).u8(o.get("click_action", 0))
        w.vec3(o.get("scale", (2.0, 2.0, 3.0)))
        w.var1(blob)
        w.u32(o.get("parent_id", 0)).u32(0)
        w.u8(16).u8(1).raw(b"\x00" * 20)
        w.var2(b"").var1(b"")
        nv = o.get("name_value", "").encode("utf-8")
        w.var2(nv).var2(b"")
        w.string1(o.get("text", "")).raw(b"\xff\xff\xff\xff")
        w.string1(o.get("media_url", "")).var1(b"").var1(b"")
        w.uuid(str(uuid.UUID(int=0))).uuid(str(uuid.UUID(int=1)))
        w.f32(0.0).u8(0).f32(0.0).u8(0).vec3((0.0, 0.0, 0.0)).vec3((0.0, 0.0, 0.0))
    return w.bytes()


def _build_compressed_payload(local_id: int, full_id: str, pos=(130.0, 130.0, 26.0), text="Tip Jar") -> bytes:
    inner = WireWriter()
    inner.uuid(full_id).u32(local_id).u8(PCODE_PRIM).u8(0).u32(2).u8(3).u8(3)  # click_action=3 (pay)
    inner.vec3((0.5, 0.5, 1.0)).vec3(pos).vec3((0.0, 0.0, 0.0))
    inner.u32(COMP_FLAG_TEXT).uuid(str(uuid.UUID(int=9)))
    inner.raw(text.encode("utf-8") + b"\x00" + b"\xff\xff\x00\xff")
    outer = WireWriter()
    outer.u64(1243547651288064).raw(struct.pack("<H", 65535)).u8(1)
    outer.u32(0).var2(inner.bytes())
    return outer.bytes()


def _build_terse_payload(local_id: int, pos=(132.0, 129.0, 25.5), is_avatar: bool = False) -> bytes:
    inner = WireWriter()
    inner.u32(local_id).u8(0).u8(1 if is_avatar else 0)
    if is_avatar:
        inner.raw(b"\x00" * 16)
    inner.vec3(pos)
    inner.raw(struct.pack("<3H3H4H", 32768, 32768, 32768, 32768, 32768, 32768, 32768, 32768, 32768, 65535))
    outer = WireWriter()
    outer.u64(1243547651288064).raw(struct.pack("<H", 65535)).u8(1)
    outer.var1(inner.bytes()).var2(b"")
    return outer.bytes()


def _build_coarse_payload(entries: list[tuple[int, int, int, str]], you_idx: int = 0) -> bytes:
    w = WireWriter()
    w.u8(len(entries))
    for x, y, z4, _ in entries:
        w.u8(x).u8(y).u8(z4)
    w.raw(struct.pack("<hh", you_idx, -1))
    w.u8(len(entries))
    for _, _, _, aid in entries:
        w.uuid(aid)
    return w.bytes()


class SlWorldCodecTests(unittest.TestCase):
    def test_parse_object_update_prim_and_avatar(self) -> None:
        aid = str(uuid.uuid4())
        pid = str(uuid.uuid4())
        payload = _build_object_update_payload([
            {
                "local_id": 1001, "full_id": aid, "pcode": PCODE_AVATAR,
                "position": (120.0, 125.0, 25.0), "scale": (0.6, 0.6, 1.8),
                "name_value": "FirstName STRING RW SV Alice\nLastName STRING RW SV Resident\n",
            },
            {
                "local_id": 1002, "full_id": pid, "pcode": PCODE_PRIM,
                "click_action": 1, "position": (122.0, 126.0, 25.0),
                "scale": (1.5, 1.5, 2.0), "text": "Touch Me",
            },
        ])
        parsed = parse_object_update(payload)
        self.assertEqual(len(parsed["objects"]), 2)
        av, prim = parsed["objects"]
        self.assertEqual(av["name"], "Alice")
        self.assertEqual(av["pcode"], PCODE_AVATAR)
        self.assertAlmostEqual(av["position"][0], 120.0, places=3)
        self.assertEqual(prim["text"], "Touch Me")
        self.assertEqual(prim["click_action"], 1)

    def test_parse_object_update_compressed(self) -> None:
        fid = str(uuid.uuid4())
        parsed = parse_object_update_compressed(_build_compressed_payload(2001, fid, text="Donate L$"))
        self.assertEqual(len(parsed["objects"]), 1)
        obj = parsed["objects"][0]
        self.assertEqual(obj["local_id"], 2001)
        self.assertEqual(obj["full_id"], fid)
        self.assertEqual(obj["text"], "Donate L$")
        self.assertEqual(obj["click_action"], 3)

    def test_parse_terse_coarse_and_kill(self) -> None:
        terse = parse_improved_terse_object_update(_build_terse_payload(1002, pos=(140.0, 141.0, 26.0), is_avatar=True))
        self.assertEqual(len(terse["updates"]), 1)
        self.assertTrue(terse["updates"][0]["is_avatar"])
        self.assertAlmostEqual(terse["updates"][0]["position"][0], 140.0, places=3)

        u1, u2 = str(uuid.uuid4()), str(uuid.uuid4())
        coarse = parse_coarse_location_update(_build_coarse_payload([(128, 128, 6, u1), (135, 140, 7, u2)], you_idx=0))
        self.assertEqual(len(coarse["avatars"]), 2)
        self.assertTrue(coarse["avatars"][0]["isSelf"])
        self.assertEqual(coarse["avatars"][1]["position"], [135.0, 140.0, 28.0])

        killed = parse_kill_object(WireWriter().u8(2).u32(1002).u32(2001).bytes())
        self.assertEqual(killed, [1002, 2001])

    def test_encode_chat_from_viewer(self) -> None:
        aid, sid = str(uuid.uuid4()), str(uuid.uuid4())
        body = encode_chat_from_viewer(aid, sid, "Hello SL!", chat_type=1, channel=0)
        self.assertTrue(body.startswith(uuid.UUID(aid).bytes + uuid.UUID(sid).bytes))
        self.assertIn(b"Hello SL!\x00", body)

    def test_world_state_priority_and_adblock(self) -> None:
        ws = SlWorldState()
        ws.apply_object_updates(parse_object_update(_build_object_update_payload([
            # Tiny invisible non-interactive script box -> should be filtered by AdBlock
            {"local_id": 1, "full_id": str(uuid.uuid4()), "position": (129.0, 128.0, 25.0), "scale": (0.01, 0.01, 0.01)},
            # Nearby avatar -> P0
            {"local_id": 2, "full_id": str(uuid.uuid4()), "pcode": PCODE_AVATAR, "position": (131.0, 128.0, 25.0), "scale": (0.6, 0.6, 1.8)},
            # Interactive prim -> P1
            {"local_id": 3, "full_id": str(uuid.uuid4()), "click_action": 1, "position": (135.0, 128.0, 25.0), "scale": (1.0, 1.0, 1.0), "text": "Board"},
            # Far non-interactive prim beyond 96m -> culled by max_distance
            {"local_id": 4, "full_id": str(uuid.uuid4()), "position": (250.0, 250.0, 25.0), "scale": (4.0, 4.0, 4.0)},
        ])))
        snap = ws.snapshot((128.0, 128.0, 25.0), max_distance=96.0, adblock=True)
        self.assertEqual(snap["filteredOut"], 1)
        ids = [o["localId"] for o in snap["objects"]]
        self.assertEqual(ids, [2, 3])
        self.assertEqual(snap["objects"][0]["priority"], "P0")
        self.assertEqual(snap["objects"][1]["priority"], "P1")

        # Disabling AdBlock includes the tiny script box
        snap_no_ab = ws.snapshot((128.0, 128.0, 25.0), max_distance=96.0, adblock=False)
        self.assertEqual(snap_no_ab["filteredOut"], 0)
        self.assertIn(1, [o["localId"] for o in snap_no_ab["objects"]])

        # KillObject removes local_id 3
        self.assertEqual(ws.apply_kill_objects([3]), 1)
        snap2 = ws.snapshot((128.0, 128.0, 25.0), adblock=True)
        self.assertEqual([o["localId"] for o in snap2["objects"]], [2])


class _FakeWorldSocket:
    def __init__(self, agent_id: str, session_id: str) -> None:
        self.agent_id = agent_id
        self.session_id = session_id
        self.sent: list[dict] = []
        self.inbox: list[bytes] = []
        self._seq = 10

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
        self.sent.append(p)
        if p["id"] == MSG_USE_CIRCUIT_CODE:
            # ACK + RegionHandshake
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
            # Push real world packets right after entry
            obj_payload = _build_object_update_payload([
                {"local_id": 501, "full_id": str(uuid.uuid4()), "click_action": 1, "position": (130.0, 128.0, 25.0), "text": "Welcome"},
                {"local_id": 502, "full_id": str(uuid.uuid4()), "position": (131.0, 128.0, 25.0), "scale": (0.01, 0.01, 0.01)},
            ])
            self.inbox.append(build_packet(self._next_seq(), MSG_OBJECT_UPDATE, obj_payload))
            coarse_payload = _build_coarse_payload([(128, 128, 6, self.agent_id), (132, 130, 6, str(uuid.uuid4()))], you_idx=0)
            self.inbox.append(build_packet(self._next_seq(), MSG_COARSE_LOCATION_UPDATE, coarse_payload))
        elif p["id"] == MSG_LOGOUT_REQUEST:
            self.inbox.append(build_packet(self._next_seq(), MSG_LOGOUT_REPLY, WireWriter().uuid(self.agent_id).uuid(self.session_id).bytes()))
        return len(raw)

    def recvfrom(self, n: int):
        if self.inbox:
            return self.inbox.pop(0), ("127.0.0.1", 13000)
        import socket
        raise socket.timeout()


class WorldGatewayIntegrationTests(unittest.TestCase):
    def test_world_snapshot_chat_and_control_over_http(self) -> None:
        aid = str(uuid.uuid4())
        sid = str(uuid.uuid4())
        fake_sock = _FakeWorldSocket(aid, sid)

        def fake_http_post(url, body, timeout):
            return {
                "status": "Complete",
                "responses": {
                    "login": "true",
                    "agent_id": aid,
                    "session_id": sid,
                    "secure_session_id": str(uuid.uuid4()),
                    "circuit_code": 42,
                    "sim_ip": "127.0.0.1",
                    "sim_port": 13000,
                    "region_x": 256000,
                    "region_y": 256000,
                    "seed_capability": "https://sim.example/cap/seed",
                    "display_name": "Test Resident",
                },
            }

        def client_factory(record, **kwargs):
            return SlRegionClient(record, socket_factory=lambda *a, **kw: fake_sock, **kwargs)

        srv = make_server(
            "127.0.0.1", 0,
            http_post=fake_http_post,
            region_client_factory=client_factory,
            caps_fetcher=lambda seed, names, timeout=5: {"GetTexture": "https://sim.example/cap/secret-tex"},
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            def req(method: str, path: str, body=None):
                data = json.dumps(body).encode("utf-8") if body is not None else None
                headers = {"Content-Type": "application/json"} if data is not None else {}
                r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            code, login = req("POST", "/sl/login", {"username": "tester", "password": "pw"})
            self.assertEqual(code, 200)
            ws_tok = login["webSession"]

            code, entered = req("POST", "/sl/enter", {"webSession": ws_tok})
            self.assertEqual(code, 200)
            self.assertTrue(entered["entered"])

            # Wait briefly for background pump to ingest queued world packets
            import time
            deadline = time.time() + 2.0
            snap = {}
            while time.time() < deadline:
                code, snap = req("GET", f"/sl/world/snapshot?webSession={ws_tok}&adblock=1")
                if snap.get("objects"):
                    break
                time.sleep(0.05)

            self.assertEqual(code, 200)
            self.assertEqual(snap["regionName"], "Halosaur")
            self.assertEqual(snap["filteredOut"], 1)
            self.assertEqual([o["localId"] for o in snap["objects"]], [501])
            self.assertEqual(len(snap["avatars"]), 2)

            # Send live SL local chat
            code, chat_res = req("POST", "/sl/chat", {"webSession": ws_tok, "message": "Hi Halosaur!", "type": 1, "channel": 0})
            self.assertEqual(code, 200)
            self.assertTrue(chat_res["ok"])
            self.assertTrue(any(p["id"] == MSG_CHAT_FROM_VIEWER for p in fake_sock.sent))

            # Send live movement control
            code, ctrl_res = req("POST", "/sl/control", {"webSession": ws_tok, "controlFlags": AGENT_CONTROL_AT_POS, "yaw": 0.5, "pitch": 0.0})
            self.assertEqual(code, 200)
            self.assertEqual(ctrl_res["controlFlags"], AGENT_CONTROL_AT_POS)

            code, _ = req("POST", "/sl/logout", {"webSession": ws_tok})
            self.assertEqual(code, 200)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
