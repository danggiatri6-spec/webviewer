"""Tests for the SL UDP region circuit client (wire codecs + handshake state machine)."""
from __future__ import annotations

import struct
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway import sl_region as R

AGENT = "11111111-2222-4333-8444-555555555555"
SESSION = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def make_handshake_payload():
    w = R.WireWriter()
    # RegionInfo Single
    w.u32(0x00000001).u8(13).string1("Ahern").uuid(str(uuid.UUID(int=7)))
    w.u8(1).f32(20.0).f32(1.0).uuid(str(uuid.UUID(int=8)))
    for i in range(4):
        w.uuid(str(uuid.UUID(int=10 + i)))
    for i in range(4):
        w.uuid(str(uuid.UUID(int=20 + i)))
    for v in (10.0, 12.0, 14.0, 16.0):
        w.f32(v)
    for v in (5.0, 6.0, 7.0, 8.0):
        w.f32(v)
    # RegionInfo2
    w.uuid(str(uuid.UUID(int=30)))
    # RegionInfo3
    w.raw(struct.pack("<ii", 5, 2)).string1("SL").string1("SKU").string1("Mainland")
    # RegionInfo4 Variable: 1 entry
    w.u8(1).u64(0x1).u64(0x2)
    return w.bytes()


def make_agent_movement_complete_payload(pos=(128.5, 64.25, 25.0)):
    w = R.WireWriter()
    w.uuid(AGENT).uuid(SESSION).vec3(pos).vec3((1.0, 0.0, 0.0)).u64(0x100000001).u32(1234)
    w.var2("SLTest 1.0".encode())
    return w.bytes()


class FakeSocket:
    def __init__(self, script):
        self.script = list(script)
        self.sent = []
        self.timeout = 0.25
        self.closed = False

    def settimeout(self, t):
        self.timeout = t

    def gettimeout(self):
        return self.timeout

    def connect(self, addr):
        self.addr = addr

    def send(self, data):
        self.sent.append(bytes(data))
        return len(data)

    def recvfrom(self, n):
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item, self.addr
        import socket
        raise socket.timeout()

    def close(self):
        self.closed = True


class RegionWireTests(unittest.TestCase):
    def test_zerocode_roundtrip(self):
        for body in [b"", b"abc", b"\x00", b"a\x00\x00\x00b", b"\x00" * 3,
                     b"\x00" * 255, b"\x00" * 300 + b"x" + b"\x00" * 2]:
            enc = R.zerocode_encode(body)
            self.assertEqual(R.zerocode_decode(enc), body, f"len={len(body)}")

    def test_packet_build_parse_roundtrip_low_medium_high(self):
        for mid in (R.MSG_START_PING_CHECK, R.MSG_COARSE_LOCATION_UPDATE, R.MSG_USE_CIRCUIT_CODE):
            pkt = R.build_packet(7, mid, b"\x01\x02\x03", reliable=True, zerocode=True)
            p = R.parse_packet(pkt)
            self.assertEqual(p["id"], mid)
            self.assertEqual(p["payload"], b"\x01\x02\x03")
            self.assertEqual(p["seq"], 7)
            self.assertTrue(p["flags"] & R.RELIABLE_FLAG)

    def test_packet_ack_tail(self):
        pkt = R.build_packet(9, R.MSG_PACKET_ACK, R.encode_packet_ack([1, 2]), acks=[11, 12])
        p = R.parse_packet(pkt)
        self.assertEqual(p["acks"], [11, 12])
        self.assertEqual(p["payload"], R.encode_packet_ack([1, 2]))

    def test_handshake_codecs(self):
        info = R.parse_region_handshake(make_handshake_payload())
        self.assertEqual(info["sim_name"], "Ahern")
        self.assertEqual(info["water_height"], 20.0)
        self.assertEqual(info["region_flags"], 0x1)
        self.assertEqual(info["product_name"], "Mainland")
        self.assertEqual(info["region_flags_extended"], 1)
        self.assertEqual(info["region_protocols"], 2)
        mc = R.parse_agent_movement_complete(make_agent_movement_complete_payload())
        self.assertEqual(mc["agent_id"], AGENT)
        self.assertEqual(mc["position"], (128.5, 64.25, 25.0))
        self.assertEqual(mc["region_handle"], 0x100000001)
        self.assertEqual(mc["channel_version"], "SLTest 1.0")

    def test_outgoing_bodies(self):
        body = R.encode_use_circuit_code(4242, SESSION, AGENT)
        self.assertEqual(len(body), 4 + 16 + 16)
        self.assertEqual(struct.unpack("<I", body[:4])[0], 4242)
        self.assertEqual(str(uuid.UUID(bytes=body[4:20])), SESSION)
        au = R.encode_agent_update(AGENT, SESSION)
        self.assertEqual(len(au), 16 + 16 + 16 + 16 + 1 + 12 * 4 + 4 + 4 + 1)
        reply = R.encode_region_handshake_reply(AGENT, SESSION)
        self.assertEqual(len(reply), 36)
        self.assertEqual(struct.unpack("<I", reply[32:])[0], 0x6)


class RegionHandshakeTests(unittest.TestCase):
    def test_full_handshake_flow_with_fake_socket(self):
        hs_payload = make_handshake_payload()
        # Simulator packet 100: RegionHandshake reliable+zerocoded, piggyback ACK of our seq 1.
        hs_pkt = R.build_packet(100, R.MSG_REGION_HANDSHAKE, hs_payload,
                                reliable=True, zerocode=True, acks=[1])
        # AgentMovementComplete packet 101 reliable, ACK both reply (2) and movement (3).
        mc_pkt = R.build_packet(101, R.MSG_AGENT_MOVEMENT_COMPLETE,
                                make_agent_movement_complete_payload(),
                                reliable=True, acks=[2, 3])
        ping_pkt = R.build_packet(102, R.MSG_START_PING_CHECK, bytes([5]), reliable=False)
        fake = FakeSocket([hs_pkt, mc_pkt, ping_pkt])
        events = []
        client = R.SlRegionClient(
            {"agent_id": AGENT, "session_id": SESSION, "circuit_code": 4242,
             "sim_ip": "127.0.0.1", "sim_port": 13000, "region_x": 1, "region_y": 2,
             "seed_capability": "http://127.0.0.1:1/seed"},
            timeout=0.05, on_event=lambda e, d: events.append(e),
            socket_factory=lambda *a: fake,
        )
        client.start_handshake()
        # seq 1: UseCircuitCode reliable
        p1 = R.parse_packet(fake.sent[-1])
        self.assertEqual(p1["id"], R.MSG_USE_CIRCUIT_CODE)
        self.assertTrue(p1["flags"] & R.RELIABLE_FLAG)
        self.assertEqual(len(p1["payload"]), 36)
        # Receive RegionHandshake: ACK seq1 -> sends CompleteAgentMovement (seq3),
        # handshake reply (seq2), and ACKs incoming reliable packet 100.
        self.assertTrue(client.poll_once(0.05))
        self.assertFalse(client.state.connected)
        self.assertEqual(client.state.region_name, "Ahern")
        self.assertTrue(client.state.handshake_replied)
        sent_ids = [R.parse_packet(x)["id"] for x in fake.sent]
        self.assertIn(R.MSG_REGION_HANDSHAKE_REPLY, sent_ids)
        self.assertIn(R.MSG_COMPLETE_AGENT_MOVEMENT, sent_ids)
        # ACK for incoming reliable seq 100 must be sent (piggybacked on reply
        # or as a standalone PacketAck).
        ack_seen = any(100 in R.parse_packet(x)["acks"] for x in fake.sent)
        ack_bodies = [R.parse_packet(x)["payload"] for x in fake.sent
                      if R.parse_packet(x)["id"] == R.MSG_PACKET_ACK]
        ack_seen = ack_seen or any(struct.unpack("<I", b[1:5])[0] == 100 for b in ack_bodies)
        self.assertTrue(ack_seen, "reliable seq 100 was not acknowledged")
        # Receive AgentMovementComplete: connected, position set, sends AgentUpdate.
        self.assertTrue(client.poll_once(0.05))
        self.assertTrue(client.state.connected)
        self.assertTrue(client.state.movement_complete)
        self.assertEqual(client.state.position, (128.5, 64.25, 25.0))
        self.assertEqual(client.state.region_handle, 0x100000001)
        self.assertEqual(client.state.channel_version, "SLTest 1.0")
        last = R.parse_packet(fake.sent[-1])
        self.assertEqual(last["id"], R.MSG_AGENT_UPDATE)
        self.assertEqual(len(last["payload"]), len(R.encode_agent_update(AGENT, SESSION)))
        # Receive StartPingCheck -> reply CompletePingCheck with same ping id.
        self.assertTrue(client.poll_once(0.05))
        ping_reply = R.parse_packet(fake.sent[-1])
        self.assertEqual(ping_reply["id"], R.MSG_COMPLETE_PING_CHECK)
        self.assertEqual(ping_reply["payload"], bytes([5]))
        self.assertEqual(client.state.last_ping, 5)
        client.close()
        self.assertTrue(fake.closed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
