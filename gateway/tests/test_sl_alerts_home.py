"""Stage 13 tests: AlertMessage, TeleportProgress, TeleportFailed, and Teleport Home."""
from __future__ import annotations

import unittest
import uuid
from types import SimpleNamespace

from gateway.sl_login_gateway import LoginGateway
from gateway.sl_region import (
    MSG_ALERT_MESSAGE,
    MSG_TELEPORT_FAILED,
    MSG_TELEPORT_LANDMARK_REQUEST,
    MSG_TELEPORT_PROGRESS,
    NULL_UUID,
    WireReader,
    WireWriter,
    encode_teleport_landmark,
    parse_alert_message,
    parse_teleport_failed,
    parse_teleport_progress,
)
from gateway.sl_region_session import RegionSession


class SlAlertsAndHomeTests(unittest.TestCase):
    def test_alert_and_teleport_feedback_codecs(self):
        aid = str(uuid.uuid4())
        sid = str(uuid.uuid4())
        self.assertEqual(MSG_TELEPORT_LANDMARK_REQUEST, (0xFF, 0xFF, 0x00, 0x41))
        self.assertEqual(MSG_TELEPORT_PROGRESS, (0xFF, 0xFF, 0x00, 0x42))
        self.assertEqual(MSG_TELEPORT_FAILED, (0xFF, 0xFF, 0x00, 0x4A))
        self.assertEqual(MSG_ALERT_MESSAGE, (0xFF, 0xFF, 0x00, 0x86))

        raw_home = encode_teleport_landmark(aid, sid)
        rh = WireReader(raw_home)
        self.assertEqual(rh.uuid(), aid)
        self.assertEqual(rh.uuid(), sid)
        self.assertEqual(rh.uuid(), NULL_UUID)

        wp = WireWriter()
        wp.uuid(aid).u32(1).var1(b"Contacting new region...\x00")
        prog = parse_teleport_progress(wp.bytes())
        self.assertEqual(prog["message"], "Contacting new region...")

        wf = WireWriter()
        wf.uuid(aid).var1(b"Unable to teleport to that location.\x00")
        fail = parse_teleport_failed(wf.bytes())
        self.assertEqual(fail["reason"], "Unable to teleport to that location.")

        wa = WireWriter()
        wa.var1(b"Region restarting in 5 minutes.\x00")
        alert = parse_alert_message(wa.bytes())
        self.assertEqual(alert["message"], "Region restarting in 5 minutes.")

    def test_session_alerts_and_teleport_home_route(self):
        sent = []

        class FakeClient:
            def __init__(self, rec, timeout=0.5, on_event=None):
                self.state = SimpleNamespace(
                    connected=True,
                    region_name="Halosaur",
                    region_id=str(uuid.uuid4()),
                    region_handle=12345,
                    position=(128.0, 128.0, 25.0),
                    look_at=(1.0, 0.0, 0.0),
                    sim_port=13000,
                    channel_version="SL",
                    circuit_acked=True,
                    handshake_received=True,
                    handshake_replied=True,
                    movement_complete=True,
                    packets_in=1,
                    packets_out=1,
                    last_ping=None,
                )

            def send_teleport_home(self) -> int:
                sent.append("home")
                return 42

        gw = LoginGateway()
        rec = {
            "agent_id": str(uuid.uuid4()),
            "session_id": str(uuid.uuid4()),
            "secure_session_id": str(uuid.uuid4()),
            "circuit_code": 9,
            "sim_ip": "127.0.0.1",
            "sim_port": 13000,
        }
        rs = RegionSession(rec, client_factory=FakeClient, enable_event_queue=False)
        rs._on_event("alert_message", {"message": "No room to sit here."})
        rs._on_event("teleport_progress", {"message": "Resolving destination..."})
        rs._on_event("teleport_failed", {"reason": "Parcel is full."})

        pub = rs.public_state()
        self.assertEqual(len(pub["alerts"]), 3)
        self.assertEqual([a["kind"] for a in pub["alerts"]], ["alert", "tp_progress", "tp_failed"])

        token = gw.sessions.store(rec)
        gw.sessions.get(token)["region_session"] = rs
        code, res = gw.handle_teleport_home({"webSession": token})
        self.assertEqual(code, 200)
        self.assertEqual(res["destination"], "home")
        self.assertEqual(sent, ["home"])


if __name__ == "__main__":
    unittest.main()
