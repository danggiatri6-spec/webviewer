"""Unit tests for TextureEntry decoding, EventQueueGet CAPS polling, and ObjectGrab/DeGrab touch."""
from __future__ import annotations

import json
import struct
import threading
import unittest
import urllib.request
import uuid

from gateway import llsd
from gateway.sl_event_queue import SlEventQueueClient, summarize_eq_event
from gateway.sl_login_gateway import make_server
from gateway.sl_region import (
    MSG_AGENT_MOVEMENT_COMPLETE,
    MSG_COMPLETE_AGENT_MOVEMENT,
    MSG_LOGOUT_REPLY,
    MSG_LOGOUT_REQUEST,
    MSG_OBJECT_DEGRAB,
    MSG_OBJECT_GRAB,
    MSG_PACKET_ACK,
    MSG_REGION_HANDSHAKE,
    MSG_USE_CIRCUIT_CODE,
    SlRegionClient,
    WireWriter,
    build_packet,
    parse_packet,
)
from gateway.sl_world import parse_texture_entry


class TextureEntryAndEventQueueTests(unittest.TestCase):
    def test_parse_texture_entry_default_uuid_and_rgba(self) -> None:
        tex_uuid = str(uuid.uuid4())
        # Default UUID (16 bytes) + 0x00 end-of-UUIDs + RGBA (r=255, g=128, b=0, a_inv=0 -> alpha=1.0)
        blob = uuid.UUID(tex_uuid).bytes + b"\x00" + bytes([255, 128, 0, 0])
        res = parse_texture_entry(blob)
        self.assertEqual(res["texture_id"], tex_uuid)
        self.assertEqual(res["color"], [1.0, round(128 / 255.0, 3), 0.0, 1.0])

    def test_event_queue_poll_502_then_teleport_event(self) -> None:
        responses = [
            (502, b""),  # normal SL long-poll timeout
            (200, llsd.dumps({
                "id": 42,
                "events": [
                    {
                        "message": "TeleportFinish",
                        "body": {
                            "Info": [{
                                "SimPort": 13001,
                                "RegionHandle": 999999,
                                "SeedCapability": "https://sim2.example/cap/secret-seed",
                            }]
                        },
                    }
                ],
            })),
        ]
        seen_events = []

        def fake_post(url: str, body: bytes, timeout: float):
            return responses.pop(0) if responses else (404, b"")

        eq = SlEventQueueClient(
            "https://sim.example/cap/secret-eq",
            on_event=lambda msg, summary: seen_events.append((msg, summary)),
            http_post=fake_post,
        )
        self.assertEqual(eq.poll_once(), 0)  # 502 idle timeout
        self.assertEqual(eq.last_error, "")
        self.assertEqual(eq.poll_once(), 1)  # TeleportFinish
        self.assertEqual(eq.ack_id, 42)
        self.assertEqual(len(seen_events), 1)
        msg, summary = seen_events[0]
        self.assertEqual(msg, "TeleportFinish")
        self.assertEqual(summary["simPort"], 13001)
        self.assertTrue(summary["hasSeedCap"])
        # Secret seed URL must never leak into public summary
        self.assertNotIn("secret-seed", json.dumps(eq.public_state()))
        self.assertNotIn("secret-eq", json.dumps(eq.public_state()))

    def test_touch_endpoint_sends_grab_and_degrab(self) -> None:
        aid, sid = str(uuid.uuid4()), str(uuid.uuid4())
        sent_ids: list[tuple[int, ...]] = []

        class _TouchSocket:
            def __init__(self) -> None:
                self.inbox: list[bytes] = []
                self._seq = 30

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

        sock = _TouchSocket()
        srv = make_server(
            "127.0.0.1", 0,
            http_post=lambda url, body, t: {
                "status": "Complete",
                "responses": {
                    "login": "true", "agent_id": aid, "session_id": sid,
                    "secure_session_id": str(uuid.uuid4()), "circuit_code": 88,
                    "sim_ip": "127.0.0.1", "sim_port": 13000,
                    "region_x": 256000, "region_y": 256000,
                    "seed_capability": "https://sim.example/cap/seed",
                    "display_name": "Touch Tester",
                },
            },
            region_client_factory=lambda rec, **kw: SlRegionClient(rec, socket_factory=lambda *a, **k: sock, **kw),
            caps_fetcher=lambda seed, names, timeout=5: {"EventQueueGet": "https://sim.example/cap/eq"},
            eq_http_post=lambda url, body, t: (502, b""),
            enable_event_queue=True,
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

            code, touch = req("POST", "/sl/touch", {"webSession": tok, "localId": 501})
            self.assertEqual(code, 200)
            self.assertEqual(touch["localId"], 501)
            self.assertIn(MSG_OBJECT_GRAB, sent_ids)
            self.assertIn(MSG_OBJECT_DEGRAB, sent_ids)

            req("POST", "/sl/logout", {"webSession": tok})
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
