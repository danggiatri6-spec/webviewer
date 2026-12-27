"""Stage 12 tests: TeleportLureRequest, MapNameRequest/MapBlockReply, SLURL parser & routes."""
from __future__ import annotations

import threading
import unittest
import uuid
from types import SimpleNamespace

from gateway.sl_login_gateway import LoginGateway
from gateway.sl_region import (
    MSG_MAP_BLOCK_REPLY,
    MSG_MAP_NAME_REQUEST,
    MSG_TELEPORT_LURE_REQUEST,
    WireReader,
    WireWriter,
    encode_map_name_request,
    encode_teleport_lure_request,
    parse_map_block_reply,
    region_handle_from_grid,
)
from gateway.sl_region_session import RegionSession, parse_slurl


class SlLureAndSlurlTests(unittest.TestCase):
    def test_teleport_lure_and_map_codecs(self):
        aid = str(uuid.uuid4())
        sid = str(uuid.uuid4())
        lure_id = str(uuid.uuid4())
        self.assertEqual(MSG_TELEPORT_LURE_REQUEST, (0xFF, 0xFF, 0x00, 0x47))
        self.assertEqual(MSG_MAP_NAME_REQUEST, (0xFF, 0xFF, 0x01, 0x98))
        self.assertEqual(MSG_MAP_BLOCK_REPLY, (0xFF, 0xFF, 0x01, 0x99))

        raw_lure = encode_teleport_lure_request(aid, sid, lure_id)
        r = WireReader(raw_lure)
        self.assertEqual(r.uuid(), aid)
        self.assertEqual(r.uuid(), sid)
        self.assertEqual(r.uuid(), lure_id)
        self.assertEqual(r.u32(), 0)

        raw_map = encode_map_name_request(aid, sid, "Halosaur")
        rm = WireReader(raw_map)
        self.assertEqual(rm.uuid(), aid)
        self.assertEqual(rm.uuid(), sid)
        self.assertEqual(rm.u32(), 0)
        self.assertEqual(rm.u32(), 0)
        self.assertEqual(rm.u8(), 0)
        self.assertEqual(rm.var1().rstrip(b"\x00").decode(), "Halosaur")

        # Build a synthetic MapBlockReply
        img_id = str(uuid.uuid4())
        w = WireWriter()
        w.uuid(aid)
        w.u32(0)
        w.u8(1)
        w.u16(1000)
        w.u16(1001)
        w.var1(b"Halosaur\x00")
        w.u8(13)
        w.u32(0)
        w.u8(20)
        w.u8(5)
        w.uuid(img_id)
        reply = parse_map_block_reply(w.bytes())
        self.assertEqual(len(reply["regions"]), 1)
        reg = reply["regions"][0]
        self.assertEqual(reg["name"], "Halosaur")
        self.assertEqual(reg["handle"], region_handle_from_grid(1000, 1001))
        self.assertEqual(reg["agents"], 5)

    def test_parse_slurl_variants(self):
        p1 = parse_slurl("secondlife://Halosaur/116/201/53")
        self.assertEqual(p1, {"region": "Halosaur", "x": 116.0, "y": 201.0, "z": 53.0})

        p2 = parse_slurl("https://maps.secondlife.com/secondlife/Sandbox%20Plaza/10/20/30")
        self.assertEqual(p2, {"region": "Sandbox Plaza", "x": 10.0, "y": 20.0, "z": 30.0})

        p3 = parse_slurl("Ahern/128/128")
        self.assertEqual(p3, {"region": "Ahern", "x": 128.0, "y": 128.0, "z": 25.0})

        with self.assertRaises(ValueError):
            parse_slurl("https://example.com/not-a-slurl")

    def test_gateway_lure_accept_and_slurl_teleport_resolution(self):
        sent = []
        lure_id = str(uuid.uuid4())

        class FakeClient:
            def __init__(self, rec, timeout=0.5, on_event=None):
                self.on_event = on_event
                self.state = SimpleNamespace(
                    connected=True,
                    region_name="CurrentSim",
                    region_handle=region_handle_from_grid(100, 100),
                    position=(128.0, 128.0, 25.0),
                )

            def send_teleport_lure_accept(self, lid: str) -> int:
                sent.append(("lure", lid))
                return 11

            def send_map_name_request(self, name: str) -> int:
                sent.append(("map_req", name))
                # Simulate async simulator MapBlockReply arriving on another thread
                def deliver():
                    self.on_event("map_block", {
                        "regions": [{
                            "name": "Target Island",
                            "gridX": 1000,
                            "gridY": 1002,
                            "handle": region_handle_from_grid(1000, 1002),
                        }]
                    })
                threading.Timer(0.02, deliver).start()
                return 12

            def send_teleport(self, handle: int, pos: tuple[float, float, float]) -> int:
                sent.append(("tp", handle, pos))
                return 13

        gw = LoginGateway()
        rec = {
            "agent_id": str(uuid.uuid4()),
            "session_id": str(uuid.uuid4()),
            "secure_session_id": str(uuid.uuid4()),
            "circuit_code": 7,
            "sim_ip": "127.0.0.1",
            "sim_port": 13000,
        }
        rs = RegionSession(rec, client_factory=FakeClient, enable_event_queue=False)
        token = gw.sessions.store(rec)
        gw.sessions.get(token)["region_session"] = rs

        code, res_lure = gw.handle_teleport_lure({"webSession": token, "lureId": lure_id})
        self.assertEqual(code, 200)
        self.assertEqual(res_lure["lureId"], lure_id)
        self.assertEqual(sent[0], ("lure", lure_id))

        code, res_tp = gw.handle_teleport_slurl({
            "webSession": token,
            "slurl": "secondlife://Target%20Island/64/96/30",
        })
        self.assertEqual(code, 200)
        self.assertEqual(res_tp["region"], "Target Island")
        self.assertEqual(res_tp["regionHandle"], region_handle_from_grid(1000, 1002))
        self.assertEqual(sent[-1], ("tp", region_handle_from_grid(1000, 1002), (64.0, 96.0, 30.0)))


if __name__ == "__main__":
    unittest.main()
