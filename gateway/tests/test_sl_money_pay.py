"""Unit tests for Stage 5 real SL economy (Balance, PayPrice, two-step MoneyTransferRequest)."""
from __future__ import annotations

import json
import time
import unittest
import urllib.error
import urllib.request
import uuid

from gateway.sl_login_gateway import LoginGateway, make_server
from gateway.sl_region import (
    MSG_MONEY_BALANCE_REPLY,
    MSG_MONEY_BALANCE_REQUEST,
    MSG_MONEY_TRANSFER_REQUEST,
    MSG_PAY_PRICE_REPLY,
    MSG_REQUEST_PAY_PRICE,
    NULL_UUID,
    TRANS_GIFT,
    TRANS_PAY_OBJECT,
    WireReader,
    WireWriter,
    build_packet,
    encode_money_balance_request,
    encode_money_transfer_request,
    encode_request_pay_price,
    parse_money_balance_reply,
    parse_packet,
    parse_pay_price_reply,
)
from gateway.sl_region_session import RegionSession

AGENT_ID = "11111111-2222-3333-4444-555555555555"
SESSION_ID = "66666666-7777-8888-9999-aaaaaaaaaaaa"
OBJECT_ID = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"
AVATAR_ID = "12345678-1234-5678-1234-567812345678"


class FakeEconomyClient:
    def __init__(self, record, *, timeout=0.5, on_event=None):
        self.record = record
        self.on_event = on_event
        self.region_x = 1000
        self.region_y = 1000
        self.sent_balance_reqs = 0
        self.sent_pay_price_reqs: list[str] = []
        self.sent_transfers: list[dict] = []
        self._seq = 10

        class _State:
            connected = True
            region_name = "Halosaur"
            region_id = "ef342838-f1c1-4a45-896d-7fe26f288354"
            region_handle = 1243547651288064
            sim_port = 13001
            position = (128.0, 128.0, 25.0)
            look_at = (1.0, 0.0, 0.0)
            channel_version = "Second Life Server"
            circuit_acked = True
            handshake_received = True
            handshake_replied = True
            movement_complete = True
            packets_in = 5
            packets_out = 5
            last_ping = 1
            control_flags = 0

        self.state = _State()

    def start_handshake(self):
        pass

    def poll_once(self, timeout=0.1):
        time.sleep(min(timeout, 0.01))
        return False

    def send_agent_update(self):
        pass

    def logout(self, wait=1.0):
        pass

    def close(self):
        pass

    def request_money_balance(self) -> int:
        self.sent_balance_reqs += 1
        self._seq += 1
        if self.on_event:
            self.on_event("money_balance", {
                "agent_id": AGENT_ID,
                "transaction_id": NULL_UUID,
                "success": True,
                "balance": 250,
                "description": "Balance refreshed",
            })
        return self._seq

    def request_pay_price(self, object_id: str) -> int:
        self.sent_pay_price_reqs.append(object_id)
        self._seq += 1
        if self.on_event:
            self.on_event("pay_price", {
                "object_id": object_id,
                "default_price": -1,  # hide custom box
                "buttons": [10, 25, -1, 100],
            })
        return self._seq

    def send_money_transfer(self, dest_id: str, amount: int, *,
                            is_object: bool = True, description: str = "") -> int:
        self._seq += 1
        self.sent_transfers.append({
            "dest_id": dest_id,
            "amount": amount,
            "is_object": is_object,
            "description": description,
            "seq": self._seq,
        })
        return self._seq


class TestEconomyWireCodecs(unittest.TestCase):
    def test_money_balance_request_and_reply_roundtrip(self):
        req = encode_money_balance_request(AGENT_ID, SESSION_ID)
        self.assertEqual(len(req), 48)
        pkt = build_packet(7, MSG_MONEY_BALANCE_REQUEST, req, reliable=True, zerocode=True)
        parsed = parse_packet(pkt)
        self.assertEqual(parsed["name"], "MoneyBalanceRequest")
        r = WireReader(parsed["payload"])
        self.assertEqual(r.uuid(), AGENT_ID)
        self.assertEqual(r.uuid(), SESSION_ID)
        self.assertEqual(r.uuid(), NULL_UUID)

        # Build MoneyBalanceReply with TransactionInfo block
        reply_body = (
            WireWriter()
            .uuid(AGENT_ID)
            .uuid(NULL_UUID)
            .u8(1)
            .s32(1420)
            .s32(512)
            .s32(0)
            .var1(b"Paid Tip Jar L$20\x00")
            .s32(TRANS_PAY_OBJECT)
            .uuid(AGENT_ID)
            .u8(0)
            .uuid(OBJECT_ID)
            .u8(0)
            .s32(20)
            .var1(b"Tip Jar\x00")
            .bytes()
        )
        reply_pkt = build_packet(8, MSG_MONEY_BALANCE_REPLY, reply_body, reliable=True)
        parsed_reply = parse_packet(reply_pkt)
        self.assertEqual(parsed_reply["name"], "MoneyBalanceReply")
        info = parse_money_balance_reply(parsed_reply["payload"])
        self.assertTrue(info["success"])
        self.assertEqual(info["balance"], 1420)
        self.assertEqual(info["description"], "Paid Tip Jar L$20")
        self.assertEqual(info["transaction_type"], TRANS_PAY_OBJECT)
        self.assertEqual(info["dest_id"], OBJECT_ID)
        self.assertEqual(info["amount"], 20)
        self.assertEqual(info["item_description"], "Tip Jar")

    def test_pay_price_request_and_reply(self):
        req = encode_request_pay_price(OBJECT_ID)
        self.assertEqual(len(req), 16)
        pkt = build_packet(9, MSG_REQUEST_PAY_PRICE, req, reliable=True)
        self.assertEqual(parse_packet(pkt)["name"], "RequestPayPrice")

        reply_body = (
            WireWriter()
            .uuid(OBJECT_ID)
            .s32(-2)
            .u8(4)
            .s32(5)
            .s32(10)
            .s32(-1)
            .s32(50)
            .bytes()
        )
        reply_pkt = build_packet(10, MSG_PAY_PRICE_REPLY, reply_body, reliable=True)
        info = parse_pay_price_reply(parse_packet(reply_pkt)["payload"])
        self.assertEqual(info["object_id"], OBJECT_ID)
        self.assertEqual(info["default_price"], -2)
        self.assertEqual(info["buttons"], [5, 10, -1, 50])

    def test_money_transfer_request_encoding(self):
        body_obj = encode_money_transfer_request(
            AGENT_ID, SESSION_ID, OBJECT_ID, 50, is_object=True, description="Coffee",
        )
        pkt = build_packet(11, MSG_MONEY_TRANSFER_REQUEST, body_obj, reliable=True, zerocode=True)
        parsed = parse_packet(pkt)
        self.assertEqual(parsed["name"], "MoneyTransferRequest")
        r = WireReader(parsed["payload"])
        self.assertEqual(r.uuid(), AGENT_ID)
        self.assertEqual(r.uuid(), SESSION_ID)
        self.assertEqual(r.uuid(), AGENT_ID)
        self.assertEqual(r.uuid(), OBJECT_ID)
        self.assertEqual(r.u8(), 0)
        self.assertEqual(r.s32(), 50)
        self.assertEqual(r.u8(), 0)
        self.assertEqual(r.u8(), 0)
        self.assertEqual(r.s32(), TRANS_PAY_OBJECT)
        self.assertEqual(r.string1(), "Coffee")

        body_av = encode_money_transfer_request(
            AGENT_ID, SESSION_ID, AVATAR_ID, 15, is_object=False, description="Gift",
        )
        r2 = WireReader(body_av)
        for _ in range(4):
            r2.uuid()
        r2.u8()
        self.assertEqual(r2.s32(), 15)
        r2.u8()
        r2.u8()
        self.assertEqual(r2.s32(), TRANS_GIFT)

        with self.assertRaises(ValueError):
            encode_money_transfer_request(AGENT_ID, SESSION_ID, OBJECT_ID, 0)
        with self.assertRaises(ValueError):
            encode_money_transfer_request(AGENT_ID, SESSION_ID, OBJECT_ID, -10)


class TestTwoStepPayGate(unittest.TestCase):
    def _make_session(self, max_pay_amount=500):
        rec = {
            "agent_id": AGENT_ID,
            "session_id": SESSION_ID,
            "circuit_code": 12345,
            "sim_ip": "127.0.0.1",
            "sim_port": 13001,
            "seed_capability": "https://sim.example/seed",
        }
        rs = RegionSession(
            rec,
            client_factory=FakeEconomyClient,
            caps_fetcher=lambda seed, names, timeout=5: {"GetTexture": "https://sim.example/tex"},
            enable_event_queue=False,
            max_pay_amount=max_pay_amount,
        )
        rs.start(timeout=1.0)
        return rs

    def test_initial_balance_and_pay_price(self):
        rs = self._make_session()
        try:
            st = rs.public_state()
            self.assertEqual(st["moneyBalance"], 250)
            self.assertEqual(rs.client.sent_balance_reqs, 1)

            pp = rs.get_pay_price(OBJECT_ID)
            self.assertTrue(pp["ready"])
            self.assertFalse(pp["allowCustom"])
            self.assertEqual(pp["presets"], [10, 25, 100])
        finally:
            rs.stop()

    def test_prepare_and_confirm_safety_guards(self):
        rs = self._make_session(max_pay_amount=200)
        try:
            # Invalid amounts & limits
            with self.assertRaisesRegex(ValueError, "invalid_amount"):
                rs.prepare_pay(OBJECT_ID, 0)
            with self.assertRaisesRegex(ValueError, "invalid_amount"):
                rs.prepare_pay(OBJECT_ID, True)
            with self.assertRaisesRegex(ValueError, "amount_exceeds_limit"):
                rs.prepare_pay(OBJECT_ID, 201)
            with self.assertRaisesRegex(ValueError, "invalid_dest_id"):
                rs.prepare_pay("not-a-uuid", 10)

            # Insufficient balance check (balance is 250; raise limit to test balance cap)
            rs.max_pay_amount = 1000
            with self.assertRaisesRegex(ValueError, "insufficient_balance"):
                rs.prepare_pay(OBJECT_ID, 300)

            # Confirm without prepare fails
            with self.assertRaisesRegex(ValueError, "confirm_token_required"):
                rs.confirm_pay("", OBJECT_ID, 25)
            with self.assertRaisesRegex(ValueError, "invalid_or_expired_confirm_token"):
                rs.confirm_pay("forged-token", OBJECT_ID, 25)

            # Tampered amount invalidates intent (one-shot consumed)
            prep = rs.prepare_pay(OBJECT_ID, 25, is_object=True, description="Tip")
            with self.assertRaisesRegex(ValueError, "pay_intent_mismatch"):
                rs.confirm_pay(prep["confirmToken"], OBJECT_ID, 50, is_object=True)
            # Reusing same token after mismatch fails
            with self.assertRaisesRegex(ValueError, "invalid_or_expired_confirm_token"):
                rs.confirm_pay(prep["confirmToken"], OBJECT_ID, 25, is_object=True)

            # Valid two-step pay succeeds once, replay rejected
            prep2 = rs.prepare_pay(OBJECT_ID, 25, is_object=True, description="Tip")
            res = rs.confirm_pay(prep2["confirmToken"], OBJECT_ID, 25, is_object=True)
            self.assertTrue(res["ok"])
            self.assertEqual(res["amount"], 25)
            self.assertEqual(len(rs.client.sent_transfers), 1)
            self.assertEqual(rs.client.sent_transfers[0]["dest_id"], OBJECT_ID)
            with self.assertRaisesRegex(ValueError, "invalid_or_expired_confirm_token"):
                rs.confirm_pay(prep2["confirmToken"], OBJECT_ID, 25, is_object=True)
        finally:
            rs.stop()


class TestGatewayEconomyHTTP(unittest.TestCase):
    def _req(self, url: str, method: str = "GET", body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_http_balance_pay_price_and_two_step_pay(self):
        def fake_http_post(url, body, timeout=30.0):
            return {
                "login": "true",
                "agent_id": AGENT_ID,
                "session_id": SESSION_ID,
                "secure_session_id": str(uuid.uuid4()),
                "circuit_code": 999,
                "sim_ip": "127.0.0.1",
                "sim_port": 13001,
                "seed_capability": "https://sim.example/seed",
                "first_name": "Test",
                "last_name": "Resident",
            }

        srv = make_server(
            "127.0.0.1", 0,
            http_post=fake_http_post,
            region_client_factory=FakeEconomyClient,
            caps_fetcher=lambda seed, names, timeout=5: {},
        )
        import threading
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            st, login_res = self._req(f"{base}/sl/login", "POST", {"username": "test", "password": "pw"})
            self.assertEqual(st, 200)
            ws = login_res["webSession"]

            st, enter_res = self._req(f"{base}/sl/enter", "POST", {"webSession": ws})
            self.assertEqual(st, 200)
            self.assertEqual(enter_res["moneyBalance"], 250)

            st, bal_res = self._req(f"{base}/sl/money/balance?webSession={ws}&refresh=1")
            self.assertEqual(st, 200)
            self.assertEqual(bal_res["balance"], 250)

            st, pp_res = self._req(f"{base}/sl/pay/price?webSession={ws}&objectId={OBJECT_ID}")
            self.assertEqual(st, 200)
            self.assertEqual(pp_res["presets"], [10, 25, 100])

            # Direct /sl/pay without confirmToken must fail with 400
            st, bad_pay = self._req(f"{base}/sl/pay", "POST", {
                "webSession": ws, "destId": OBJECT_ID, "amount": 10,
            })
            self.assertEqual(st, 400)
            self.assertEqual(bad_pay["error"], "confirm_token_required")

            # Prepare then confirm succeeds
            st, prep = self._req(f"{base}/sl/pay/prepare", "POST", {
                "webSession": ws, "destId": OBJECT_ID, "amount": 10, "isObject": True, "description": "Tip",
            })
            self.assertEqual(st, 200)
            self.assertTrue(prep["confirmToken"])

            st, paid = self._req(f"{base}/sl/pay", "POST", {
                "webSession": ws,
                "confirmToken": prep["confirmToken"],
                "destId": OBJECT_ID,
                "amount": 10,
                "isObject": True,
                "description": "Tip",
            })
            self.assertEqual(st, 200)
            self.assertTrue(paid["ok"])
            self.assertEqual(paid["amount"], 10)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
