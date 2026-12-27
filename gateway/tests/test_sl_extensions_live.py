"""Stage 9 tests: real SL Inventory CAPS, Social presence/display names, and Parcel Media."""
from __future__ import annotations

import unittest
import uuid

from gateway import llsd
from gateway.sl_event_queue import SlEventQueueClient, extract_parcel_properties
from gateway.sl_inventory import SlInventoryFetcher, build_inventory_tree
from gateway.sl_login import interpret_login_response, public_login_result
from gateway.sl_login_gateway import LoginGateway
from gateway.sl_region import (
    MSG_OFFLINE_NOTIFICATION,
    MSG_ONLINE_NOTIFICATION,
    MSG_PARCEL_PROPERTIES_REQUEST,
    WireReader,
    WireWriter,
    encode_parcel_properties_request,
    parse_presence_notification,
)
from gateway.sl_region_session import RegionSession
from gateway.sl_social import SlDisplayNameResolver, build_friends_snapshot


class SlExtensionsLiveTests(unittest.TestCase):
    def test_login_preserves_inventory_skeleton_privately(self):
        root_id = str(uuid.uuid4())
        cloth_id = str(uuid.uuid4())
        raw = {
            "responses": {
                "login": "true",
                "agent_id": str(uuid.uuid4()),
                "session_id": str(uuid.uuid4()),
                "secure_session_id": str(uuid.uuid4()),
                "seed_capability": "https://sim.example.com/cap/secret",
                "inventory-root": [{"folder_id": root_id}],
                "inventory-skeleton": [
                    {"folder_id": root_id, "parent_id": str(uuid.UUID(int=0)), "name": "My Inventory", "type_default": 8, "version": 1},
                    {"folder_id": cloth_id, "parent_id": root_id, "name": "Clothing", "type_default": 5, "version": 2},
                ],
                "initial-outfit": [{"folder_name": "Default"}],
            }
        }
        rec = interpret_login_response(raw)
        self.assertEqual(len(rec["inventory_skeleton"]), 2)
        self.assertEqual(len(rec["initial_outfit"]), 1)
        pub = public_login_result(rec)
        self.assertNotIn("inventory_skeleton", pub)
        self.assertNotIn("seed_capability", pub)

    def test_inventory_tree_and_caps_fetch_with_cache(self):
        root_id = str(uuid.uuid4())
        cloth_id = str(uuid.uuid4())
        trash_id = str(uuid.uuid4())
        owner_id = str(uuid.uuid4())
        item_id = str(uuid.uuid4())
        asset_id = str(uuid.uuid4())

        tree = build_inventory_tree(
            [{"folder_id": root_id}],
            [
                {"folder_id": root_id, "parent_id": str(uuid.UUID(int=0)), "name": "My Inventory", "type_default": 8, "version": 1},
                {"folder_id": trash_id, "parent_id": root_id, "name": "Trash", "type_default": 14, "version": 1},
                {"folder_id": cloth_id, "parent_id": root_id, "name": "Clothing", "type_default": 5, "version": 3},
            ],
        )
        self.assertEqual(tree["rootId"], root_id)
        self.assertEqual(tree["folderCount"], 3)
        # Trash sorted after regular folders
        self.assertEqual([c["name"] for c in tree["root"]["children"]], ["Clothing", "Trash"])

        calls = []

        def fake_post(url: str, body: bytes, timeout: float):
            calls.append((url, llsd.loads(body)))
            resp = {
                "folders": [{
                    "folder_id": uuid.UUID(cloth_id),
                    "version": 3,
                    "descendents": 1,
                    "categories": [],
                    "items": [{
                        "item_id": uuid.UUID(item_id),
                        "parent_id": uuid.UUID(cloth_id),
                        "name": "Blue Jacket",
                        "desc": "Casual coat",
                        "type": 5,
                        "inv_type": 18,
                        "asset_id": uuid.UUID(asset_id),
                        "created_at": 1700000000,
                        "flags": 0,
                    }],
                }]
            }
            return 200, llsd.dumps(resp)

        fetcher = SlInventoryFetcher("https://sim.example.com/cap/inv", owner_id, http_post=fake_post)
        res1 = fetcher.fetch_folder(cloth_id)
        res2 = fetcher.fetch_folder(cloth_id)
        self.assertEqual(len(calls), 1)  # cached
        self.assertEqual(res1["items"][0]["name"], "Blue Jacket")
        self.assertEqual(res1["items"][0]["inventoryType"], "wearable")
        self.assertEqual(res2["items"][0]["id"], item_id)

    def test_presence_notification_and_parcel_request_codecs(self):
        a1 = str(uuid.uuid4())
        a2 = str(uuid.uuid4())
        w = WireWriter()
        w.u8(2)
        w.uuid(a1)
        w.uuid(a2)
        parsed = parse_presence_notification(w.bytes())
        self.assertEqual(parsed["agent_ids"], [a1, a2])
        self.assertEqual(MSG_ONLINE_NOTIFICATION, (0xFF, 0xFF, 0x01, 0x42))
        self.assertEqual(MSG_OFFLINE_NOTIFICATION, (0xFF, 0xFF, 0x01, 0x43))
        self.assertEqual(MSG_PARCEL_PROPERTIES_REQUEST, (0xFF, 0x0B))

        body = encode_parcel_properties_request(a1, a2, 120.5, 88.25, sequence_id=-10000)
        r = WireReader(body)
        self.assertEqual(r.uuid(), a1)
        self.assertEqual(r.uuid(), a2)
        self.assertEqual(r.s32(), -10000)
        self.assertAlmostEqual(r.f32(), 120.5, places=3)
        self.assertAlmostEqual(r.f32(), 88.25, places=3)

    def test_parcel_properties_event_and_url_sanitization(self):
        ev_body = {
            "ParcelData": [{
                "LocalID": 42,
                "Name": "Halosaur Plaza",
                "Desc": "Public welcome square",
                "MusicURL": "https://stream.example.com/lofi.mp3",
                "MediaURL": "javascript:alert(1)",
                "Area": 4096,
                "SalePrice": 0,
                "ParcelFlags": 1,
                "OwnerID": str(uuid.uuid4()),
            }]
        }
        parcel = extract_parcel_properties(ev_body)
        self.assertIsNotNone(parcel)
        assert parcel is not None
        self.assertEqual(parcel["name"], "Halosaur Plaza")
        self.assertEqual(parcel["musicUrl"], "https://stream.example.com/lofi.mp3")
        self.assertEqual(parcel["mediaUrl"], "")  # sanitized!

        got = []

        def fake_eq_post(url: str, body: bytes, timeout: float):
            return 200, llsd.dumps({
                "id": 7,
                "events": [{"message": "ParcelProperties", "body": ev_body}],
            })

        eq = SlEventQueueClient("https://sim.example.com/cap/eq", on_parcel=got.append, http_post=fake_eq_post)
        self.assertEqual(eq.poll_once(), 1)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["localId"], 42)

    def test_social_display_names_and_gateway_routes(self):
        b1 = str(uuid.uuid4())
        b2 = str(uuid.uuid4())
        root_id = str(uuid.uuid4())
        owner_id = str(uuid.uuid4())

        def fake_dn_get(url: str, timeout: float):
            return 200, llsd.dumps({
                "agents": [
                    {"id": uuid.UUID(b1), "display_name": "Luna", "username": "luna.resident", "legacy_first_name": "Luna", "legacy_last_name": "Resident"},
                    {"id": uuid.UUID(b2), "display_name": "Kai", "username": "kai.smith", "legacy_first_name": "Kai", "legacy_last_name": "Smith"},
                ]
            })

        resolver = SlDisplayNameResolver("https://sim.example.com/cap/dn", http_get=fake_dn_get)
        names = resolver.resolve([b1, b2])
        snap = build_friends_snapshot(
            [{"buddy_id": b1, "buddy_rights_given": 1, "buddy_rights_has": 1},
             {"buddy_id": b2, "buddy_rights_given": 1, "buddy_rights_has": 1}],
            online_ids={b2},
            display_names=names,
        )
        self.assertEqual(snap["total"], 2)
        self.assertEqual(snap["online"], 1)
        self.assertEqual(snap["friends"][0]["name"], "Kai")  # online sorted first

        # Verify gateway handlers end-to-end with stored session + RegionSession
        gw = LoginGateway()
        rec = {
            "agent_id": owner_id,
            "session_id": str(uuid.uuid4()),
            "secure_session_id": str(uuid.uuid4()),
            "circuit_code": 123,
            "sim_ip": "127.0.0.1",
            "sim_port": 13000,
            "inventory_root": [{"folder_id": root_id}],
            "inventory_skeleton": [{"folder_id": root_id, "parent_id": str(uuid.UUID(int=0)), "name": "My Inventory", "type_default": 8}],
            "buddy_list": [{"buddy_id": b2, "buddy_rights_given": 1, "buddy_rights_has": 1}],
        }
        rs = RegionSession(rec, enable_event_queue=False)
        rs._display_name_resolver = resolver
        rs._on_event("online_notification", {"agent_ids": [b2]})
        rs._on_parcel_properties({"localId": 9, "name": "Music Cafe", "musicUrl": "https://radio.example.com/jazz", "mediaUrl": "", "area": 1024})
        token = gw.sessions.store(rec)
        gw.sessions.get(token)["region_session"] = rs

        code, inv = gw.handle_inventory_tree(token)
        self.assertEqual(code, 200)
        self.assertEqual(inv["rootId"], root_id)

        code, fld = gw.handle_inventory_folder(token, {"folderId": root_id})
        self.assertEqual(code, 200)
        self.assertEqual(fld["source"], "sl_skeleton_only")

        code, soc = gw.handle_social_friends(token)
        self.assertEqual(code, 200)
        self.assertEqual(soc["online"], 1)
        self.assertEqual(soc["friends"][0]["name"], "Kai")

        code, med = gw.handle_media_parcel(token, {})
        self.assertEqual(code, 200)
        self.assertTrue(med["hasAudio"])
        self.assertEqual(med["parcel"]["name"], "Music Cafe")


if __name__ == "__main__":
    unittest.main()
