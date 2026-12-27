"""Unit tests for the social extension (wv_social)."""
import os
import shutil
import sys
import tempfile
import unittest
from urllib.parse import parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE_DIR = os.path.dirname(HERE)
SDK_DIR = os.path.join(os.path.dirname(MODULE_DIR), "_sdk")
for p in (MODULE_DIR, SDK_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from wv_ext import Request  # noqa: E402

from wv_social.api import build_app  # noqa: E402
from wv_social.model import Friend, Group, IMSession, ValidationError  # noqa: E402
from wv_social.seed import F_ID, G_ID, IM_ID  # noqa: E402
from wv_social.service import SocialService  # noqa: E402

EXPECTED_SUMMARY = "5 位好友（3 在线）· 2 个群"


def call(app, method, path, query=None):
    qs = parse_qs(query or "", keep_blank_values=True)
    return app.dispatch(Request(method, path, qs, {}, b""))


class SocialModelTests(unittest.TestCase):
    def test_friend_validation(self):
        Friend(id=F_ID[0], name="林檎", username="linqin.qin").validate()
        with self.assertRaises(ValidationError):
            Friend(id="bad", name="x").validate()
        with self.assertRaises(ValidationError):
            Friend(id=F_ID[0], name="").validate()
        with self.assertRaises(ValidationError):
            Friend(id=F_ID[0], name="x", username="Bad Name!").validate()
        with self.assertRaises(ValidationError):
            Friend(id=F_ID[0], name="x", status="s" * 255).validate()

    def test_friend_rights_shape(self):
        f = Friend(id=F_ID[0], name="林檎", online=True, see_online=True, see_on_map=False, modify_objects=True)
        doc = f.to_dict()
        self.assertEqual(doc["rights"], {"seeOnline": True, "seeOnMap": False, "modifyObjects": True})
        self.assertTrue(doc["online"])

    def test_group_validation(self):
        Group(id=G_ID[0], name="海边建造小组", members=12, role="officer").validate()
        with self.assertRaises(ValidationError):
            Group(id=G_ID[0], name="x", members=0).validate()
        with self.assertRaises(ValidationError):
            Group(id=G_ID[0], name="x", role="admin").validate()
        with self.assertRaises(ValidationError):
            Group(id=G_ID[0], name="x", fee=-1).validate()

    def test_im_session_validation(self):
        IMSession(id=IM_ID[0], kind="direct", title="林檎", peer_id=F_ID[0]).validate()
        with self.assertRaises(ValidationError):
            IMSession(id=IM_ID[0], kind="shout", title="x", peer_id=F_ID[0]).validate()
        with self.assertRaises(ValidationError):
            IMSession(id=IM_ID[0], kind="direct", title="x", peer_id="nope").validate()
        with self.assertRaises(ValidationError):
            IMSession(id=IM_ID[0], kind="direct", title="x", peer_id=F_ID[0], unread=-1).validate()
        with self.assertRaises(ValidationError):
            IMSession(id=IM_ID[0], kind="direct", title="x", peer_id=F_ID[0], last_text="t" * 1025).validate()

    def test_im_session_json(self):
        s = IMSession(id=IM_ID[0], kind="group", title="海边建造小组", peer_id=G_ID[0], unread=1,
                      last_sender="阿澈", last_text="长椅脚本好了", last_at=123)
        doc = s.to_dict()
        self.assertEqual(doc["kind"], "group")
        self.assertEqual(doc["lastMessage"], {"from": "阿澈", "text": "长椅脚本好了", "at": 123})


class SocialServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wv-social-test-")
        self.service = SocialService(self.tmp)
        self.app = build_app(self.service, "0.2.0")

    def tearDown(self):
        self.service.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def get(self, path, query=None):
        resp = call(self.app, "GET", path, query)
        return resp.status, resp.payload

    def test_fresh_dir_seeded_once(self):
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "social.sqlite3")))
        self.assertEqual(self.service.summary_text(), EXPECTED_SUMMARY)
        again = SocialService(self.tmp)
        try:
            self.assertEqual(again.summary_text(), EXPECTED_SUMMARY)
            self.assertEqual(again.stats(), {"friends": 5, "online": 3, "groups": 2, "ims": 3, "unread": 3})
        finally:
            again.close()

    def test_summary_and_health(self):
        status, body = self.get("/summary")
        self.assertEqual(status, 200)
        self.assertEqual((body["friends"], body["online"], body["groups"], body["ims"]), (5, 3, 2, 3))
        self.assertEqual(body["unread"], 3)
        self.assertEqual(body["text"], EXPECTED_SUMMARY)
        status, body = self.get("/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["id"], "social")
        self.assertEqual(body["summary"], EXPECTED_SUMMARY)

    def test_friends_filters(self):
        status, body = self.get("/friends")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 5)
        self.assertEqual(len(body["friends"]), 5)
        # online friends sort first
        self.assertTrue(all(f["online"] for f in body["friends"][:3]))
        status, body = self.get("/friends", "online=1")
        self.assertEqual(body["total"], 3)
        self.assertEqual({f["name"] for f in body["friends"]}, {"林檎", "阿澈", "Mio"})
        status, body = self.get("/friends", "online=0")
        self.assertEqual({f["name"] for f in body["friends"]}, {"小满", "老陈"})
        status, body = self.get("/friends", "q=海岸")
        self.assertEqual(body["total"], 0)
        status, body = self.get("/friends", "q=mio")
        self.assertEqual(body["total"], 1)
        status, body = self.get("/friends", "online=sometimes")
        self.assertEqual(status, 400)

    def test_friend_detail(self):
        status, body = self.get(f"/friends/{F_ID[0]}")
        self.assertEqual(status, 200)
        self.assertEqual(body["name"], "林檎")
        self.assertEqual(body["username"], "linqin.qin")
        self.assertEqual(body["rights"], {"seeOnline": True, "seeOnMap": True, "modifyObjects": True})
        self.assertEqual(body["sessions"], [IM_ID[0]])
        status, body = self.get("/friends/f1000000-0000-4000-8000-000000000099")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "unknown_friend")
        # 老陈: offline and online-visibility revoked
        status, body = self.get(f"/friends/{F_ID[4]}")
        self.assertFalse(body["online"])
        self.assertFalse(body["rights"]["seeOnline"])

    def test_groups(self):
        status, body = self.get("/groups")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 2)
        names = [g["name"] for g in body["groups"]]
        self.assertEqual(names, ["海边建造小组", "InRealm 测试群"])
        status, body = self.get("/groups", "q=测试")
        self.assertEqual(body["total"], 1)
        status, body = self.get(f"/groups/{G_ID[0]}")
        self.assertEqual(status, 200)
        self.assertEqual(body["role"], "officer")
        self.assertEqual(body["sessions"], [IM_ID[1]])
        status, body = self.get("/groups/nope")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "unknown_group")

    def test_ims(self):
        status, body = self.get("/ims")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 3)
        self.assertEqual(body["unread"], 3)
        # newest last_at first
        self.assertEqual([s["id"] for s in body["sessions"]], [IM_ID[0], IM_ID[1], IM_ID[2]])
        self.assertEqual(body["sessions"][0]["lastMessage"]["from"], "林檎")
        status, body = self.get("/ims", "kind=direct")
        self.assertEqual({s["title"] for s in body["sessions"]}, {"林檎", "Mio"})
        status, body = self.get("/ims", "kind=group")
        self.assertEqual(body["total"], 1)
        status, body = self.get("/ims", "unread=1")
        self.assertEqual(body["total"], 2)
        self.assertEqual(body["unread"], 3)
        status, body = self.get(f"/ims/{IM_ID[2]}")
        self.assertEqual(status, 200)
        self.assertTrue(body["muted"])
        status, body = self.get("/ims/missing")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "unknown_session")

    def test_http_contract(self):
        resp = call(self.app, "POST", "/friends")
        self.assertEqual(resp.status, 405)
        self.assertEqual(resp.payload["error"], "method_not_allowed")
        resp = call(self.app, "GET", "/nope")
        self.assertEqual(resp.status, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)