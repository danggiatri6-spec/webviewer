"""Unit tests for Stage 4: Linkset child-prim world transforms and post-teleport region circuit handoff."""
from __future__ import annotations

import math
import socket
import struct
import unittest
import uuid

from gateway.sl_event_queue import extract_region_handoff
from gateway.sl_region import (
    MSG_AGENT_MOVEMENT_COMPLETE,
    MSG_COMPLETE_AGENT_MOVEMENT,
    MSG_LOGOUT_REQUEST,
    MSG_PACKET_ACK,
    MSG_REGION_HANDSHAKE,
    MSG_USE_CIRCUIT_CODE,
    SlRegionClient,
    WireWriter,
    build_packet,
    parse_packet,
)
from gateway.sl_region_session import RegionSession
from gateway.sl_world import PCODE_PRIM, SlWorldState


class LinksetTransformTests(unittest.TestCase):
    def test_child_prim_world_transform_rotated_parent(self) -> None:
        ws = SlWorldState()
        # Parent rotated +90 degrees around Z: q = (0, 0, sin(pi/4), cos(pi/4))
        s = math.sin(math.pi / 4.0)
        c = math.cos(math.pi / 4.0)
        ws.apply_object_updates({
            "objects": [
                {
                    "local_id": 100, "full_id": str(uuid.uuid4()), "parent_id": 0,
                    "pcode": PCODE_PRIM, "click_action": 0,
                    "position": (128.0, 128.0, 25.0),
                    "rotation": (0.0, 0.0, s, c),
                    "scale": (4.0, 4.0, 4.0),
                },
                {
                    # Child offset (2, 0, 1) relative to +90° Z parent -> world (128, 130, 26)
                    "local_id": 101, "full_id": str(uuid.uuid4()), "parent_id": 100,
                    "pcode": PCODE_PRIM, "click_action": 1,
                    "position": (2.0, 0.0, 1.0),
                    "rotation": (0.0, 0.0, 0.0, 1.0),
                    "scale": (1.0, 1.0, 1.0),
                    "text": "Door",
                },
                {
                    # Orphan child whose parent hasn't arrived yet -> safely skipped
                    "local_id": 102, "full_id": str(uuid.uuid4()), "parent_id": 999,
                    "pcode": PCODE_PRIM, "click_action": 0,
                    "position": (1.0, 0.0, 0.0),
                    "rotation": (0.0, 0.0, 0.0, 1.0),
                    "scale": (1.0, 1.0, 1.0),
                },
            ]
        })
        snap = ws.snapshot((128.0, 128.0, 25.0), adblock=True)
        by_id = {o["localId"]: o for o in snap["objects"]}
        self.assertIn(100, by_id)
        self.assertIn(101, by_id)
        self.assertNotIn(102, by_id)
        child_pos = by_id[101]["position"]
        self.assertAlmostEqual(child_pos[0], 128.0, places=2)
        self.assertAlmostEqual(child_pos[1], 130.0, places=2)
        self.assertAlmostEqual(child_pos[2], 26.0, places=2)


class RegionHandoffTests(unittest.TestCase):
    def test_extract_handoff_from_teleport_and_crossing(self) -> None:
        h1 = extract_region_handoff("TeleportFinish", {
            "Info": [{
                "SimIP": socket.inet_aton("10.20.30.40"),
                "SimPort": 13005,
                "RegionHandle": 555666,
                "SeedCapability": "https://sim2.example/cap/seed2",
            }]
        })
        self.assertIsNotNone(h1)
        assert h1 is not None
        self.assertEqual(h1["sim_ip"], "10.20.30.40")
        self.assertEqual(h1["sim_port"], 13005)
        self.assertEqual(h1["reason"], "teleport")

        h2 = extract_region_handoff("CrossedRegion", {
            "RegionData": [{
                "SimIP": "10.20.30.41",
                "SimPort": 13006,
                "RegionHandle": 555667,
                "SeedCapability": "https://sim3.example/cap/seed3",
            }]
        })
        self.assertIsNotNone(h2)
        assert h2 is not None
        self.assertEqual(h2["reason"], "crossing")

    def test_region_session_handoff_switches_sim_without_logout(self) -> None:
        aid, sid = str(uuid.uuid4()), str(uuid.uuid4())
        logout_sent = []

        def make_socket_for(region_name: str):
            class _SimSock:
                def __init__(self) -> None:
                    self.inbox: list[bytes] = []
                    self._seq = 50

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
                    if p["id"] == MSG_LOGOUT_REQUEST:
                        logout_sent.append(region_name)
                    elif p["id"] == MSG_USE_CIRCUIT_CODE:
                        self.inbox.append(build_packet(self._next(), MSG_PACKET_ACK, WireWriter().u8(1).u32(p["seq"]).bytes()))
                        hs = WireWriter()
                        hs.u32(0).u8(13).string1(region_name).uuid(str(uuid.UUID(int=1))).u8(0)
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
                    return len(raw)

                def recvfrom(self, n: int):
                    if self.inbox:
                        return self.inbox.pop(0), ("127.0.0.1", 13000)
                    raise socket.timeout()
            return _SimSock()

        def factory(rec, **kw):
            rname = "Halosaur" if int(rec["sim_port"]) == 13000 else "SandboxIsland"
            return SlRegionClient(rec, socket_factory=lambda *a, **k: make_socket_for(rname), **kw)

        record = {
            "agent_id": aid, "session_id": sid, "circuit_code": 123,
            "sim_ip": "127.0.0.1", "sim_port": 13000,
            "seed_capability": "https://sim1.example/cap/seed",
        }
        sess = RegionSession(
            record,
            client_factory=factory,
            caps_fetcher=lambda seed, names, timeout=5: {"GetTexture": f"{seed}/tex"},
            enable_event_queue=False,
        )
        try:
            st1 = sess.start(timeout=5.0)
            self.assertTrue(st1["connected"])
            self.assertEqual(st1["region"]["name"], "Halosaur")
            self.assertEqual(st1["handoffCount"], 0)

            # Handoff to SandboxIsland
            st2 = sess.handoff_to_region("127.0.0.1", 13005, "https://sim2.example/cap/seed2", timeout=5.0)
            self.assertTrue(st2["connected"])
            self.assertEqual(st2["region"]["name"], "SandboxIsland")
            self.assertEqual(st2["handoffCount"], 1)
            # Handoff must NOT send LogoutRequest to SL
            self.assertEqual(logout_sent, [])
        finally:
            sess.stop()


if __name__ == "__main__":
    unittest.main()
