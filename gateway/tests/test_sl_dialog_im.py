"""Unit tests for Stage 7: ScriptDialog blue-box menus & ImprovedInstantMessage (IM / TP lure)."""
from __future__ import annotations

import json
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid

from gateway.sl_login_gateway import make_server
from gateway.sl_region import (
    IM_LURE_USER,
    IM_NOTHING_SPECIAL,
    IM_TYPING_START,
    MSG_IMPROVED_INSTANT_MESSAGE,
    MSG_SCRIPT_DIALOG,
    MSG_SCRIPT_DIALOG_REPLY,
    NULL_UUID,
    WireReader,
    WireWriter,
    build_packet,
    encode_improved_instant_message,
    encode_script_dialog_reply,
    parse_improved_instant_message,
    parse_packet,
    parse_script_dialog,
)

AGENT_ID = "11111111-2222-3333-4444-555555555555"
SESSION_ID = "66666666-7777-8888-9999-aaaaaaaaaaaa"
OBJECT_ID = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"
PEER_ID = "22222222-3333-4444-5555-666666666666"


class FakeDialogImClient:
    def __init__(self, record, *, timeout=0.5, on_event=None):
        self.record = record
        self.on_event = on_event
        self.region_x = 1000
        self.region_y = 1000
        self.dialog_replies: list[dict] = []
        self.sent_ims: list[dict] = []
        self._seq = 20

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
            packets_in = 8
            packets_out = 8
            last_ping = 1
            control_flags = 0

        self.state = _State()

    def start_handshake(self):
        if self.on_event:
            self.on_event("script_dialog", {
                "object_id": OBJECT_ID,
                "first_name": "Shop",
                "last_name": "Owner",
                "object_name": "Teleporter Pad",
                "message": "Choose destination:",
                "chat_channel": -4201,
                "image_id": NULL_UUID,
                "buttons": ["Lobby", "Rooftop", "Beach"],
            })
            # Typing noise should be ignored in im_messages
            self.on_event("im", {
                "from_agent_id": PEER_ID,
                "from_name": "Alice Resident",
                "message": "",
                "dialog": IM_TYPING_START,
                "im_session_id": NULL_UUID,
            })
            # Real IM + TP lure should be kept
            self.on_event("im", {
                "from_agent_id": PEER_ID,
                "from_name": "Alice Resident",
                "message": "Come join us at the rooftop!",
                "dialog": IM_LURE_USER,
                "im_session_id": "99999999-8888-7777-6666-555555555555",
            })

    def poll_once(self, timeout=0.1):
        time.sleep(min(timeout, 0.01))
        return False

    def send_agent_update(self):
        pass

    def logout(self, wait=1.0):
        pass

    def close(self):
        pass

    def send_script_dialog_reply(self, object_id, chat_channel, button_index, button_label):
        self._seq += 1
        self.dialog_replies.append({
            "object_id": object_id,
            "chat_channel": chat_channel,
            "button_index": button_index,
            "button_label": button_label,
        })
        return self._seq

    def send_im(self, to_agent_id, message, *, from_name="", im_session_id=None, dialog=0):
        self._seq += 1
        self.sent_ims.append({
            "to_agent_id": to_agent_id,
            "message": message,
            "im_session_id": im_session_id,
            "dialog": dialog,
        })
        return self._seq


class TestDialogAndImCodecs(unittest.TestCase):
    def test_script_dialog_and_reply_roundtrip(self):
        body = (
            WireWriter()
            .uuid(OBJECT_ID)
            .var1(b"Shop\x00")
            .var1(b"Owner\x00")
            .var1(b"Vendor Box\x00")
            .var2(b"Pick a color:\x00")
            .s32(-9981)
            .uuid(NULL_UUID)
            .u8(2)
            .var1(b"Red\x00")
            .var1(b"Blue\x00")
            .bytes()
        )
        pkt = build_packet(3, MSG_SCRIPT_DIALOG, body, reliable=True)
        parsed = parse_packet(pkt)
        self.assertEqual(parsed["name"], "ScriptDialog")
        info = parse_script_dialog(parsed["payload"])
        self.assertEqual(info["object_id"], OBJECT_ID)
        self.assertEqual(info["object_name"], "Vendor Box")
        self.assertEqual(info["chat_channel"], -9981)
        self.assertEqual(info["buttons"], ["Red", "Blue"])

        rep = encode_script_dialog_reply(AGENT_ID, SESSION_ID, OBJECT_ID, -9981, 1, "Blue")
        rpkt = build_packet(4, MSG_SCRIPT_DIALOG_REPLY, rep, reliable=True, zerocode=True)
        rparsed = parse_packet(rpkt)
        self.assertEqual(rparsed["name"], "ScriptDialogReply")
        r = WireReader(rparsed["payload"])
        self.assertEqual(r.uuid(), AGENT_ID)
        self.assertEqual(r.uuid(), SESSION_ID)
        self.assertEqual(r.uuid(), OBJECT_ID)
        self.assertEqual(r.s32(), -9981)
        self.assertEqual(r.s32(), 1)
        self.assertEqual(r.string1(), "Blue")

    def test_improved_instant_message_roundtrip(self):
        body = encode_improved_instant_message(
            AGENT_ID, SESSION_ID, PEER_ID, "Hello from WebViewer!",
            from_name="Test Resident", dialog=IM_NOTHING_SPECIAL,
        )
        pkt = build_packet(5, MSG_IMPROVED_INSTANT_MESSAGE, body, reliable=True, zerocode=True)
        parsed = parse_packet(pkt)
        self.assertEqual(parsed["name"], "ImprovedInstantMessage")
        info = parse_improved_instant_message(parsed["payload"])
        self.assertEqual(info["from_agent_id"], AGENT_ID)
        self.assertEqual(info["to_agent_id"], PEER_ID)
        self.assertEqual(info["from_name"], "Test Resident")
        self.assertEqual(info["message"], "Hello from WebViewer!")
        self.assertEqual(info["dialog"], IM_NOTHING_SPECIAL)
        # Session ID never exposed in parsed dict
        self.assertNotIn("session_id", info)


class TestGatewayDialogImHTTP(unittest.TestCase):
    def _req(self, url: str, method: str = "GET", body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_http_dialog_reply_and_im_send(self):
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
            region_client_factory=FakeDialogImClient,
            caps_fetcher=lambda seed, names, timeout=5: {},
        )
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            st, login_res = self._req(f"{base}/sl/login", "POST", {"username": "test", "password": "pw"})
            self.assertEqual(st, 200)
            ws = login_res["webSession"]

            st, enter_res = self._req(f"{base}/sl/enter", "POST", {"webSession": ws})
            self.assertEqual(st, 200)
            self.assertEqual(len(enter_res["dialogs"]), 1)
            self.assertEqual(enter_res["dialogs"][0]["objectName"], "Teleporter Pad")
            # Typing start filtered out; TP lure IM kept
            self.assertEqual(len(enter_res["ims"]), 1)
            self.assertEqual(enter_res["ims"][0]["dialog"], IM_LURE_USER)

            dlg = enter_res["dialogs"][0]
            st, rep = self._req(f"{base}/sl/dialog/reply", "POST", {
                "webSession": ws,
                "dialogId": dlg["dialogId"],
                "objectId": dlg["objectId"],
                "chatChannel": dlg["chatChannel"],
                "buttonIndex": 1,
                "buttonLabel": "Rooftop",
            })
            self.assertEqual(st, 200)
            self.assertEqual(rep["buttonLabel"], "Rooftop")

            # Dialog removed from pending queue after reply
            st, reg_st = self._req(f"{base}/sl/region/status?webSession={ws}")
            self.assertEqual(st, 200)
            self.assertEqual(len(reg_st["dialogs"]), 0)

            # Empty IM rejected
            st, bad_im = self._req(f"{base}/sl/im", "POST", {
                "webSession": ws, "toAgentId": PEER_ID, "message": "   ",
            })
            self.assertEqual(st, 400)

            # Valid IM succeeds
            st, ok_im = self._req(f"{base}/sl/im", "POST", {
                "webSession": ws,
                "toAgentId": PEER_ID,
                "imSessionId": "99999999-8888-7777-6666-555555555555",
                "message": "On my way!",
            })
            self.assertEqual(st, 200)
            self.assertTrue(ok_im["ok"])
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
