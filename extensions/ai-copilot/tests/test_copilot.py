"""Unit tests for the read-only ai-copilot extension (wv_copilot)."""
import json
import os
import shutil
import sqlite3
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

from wv_ext import ApiError, Request  # noqa: E402

from wv_copilot.api import build_app  # noqa: E402
from wv_copilot.model import (  # noqa: E402
    ValidationError, analyze_chat, normalize_interactions, normalize_messages, rank_interactions,
)
from wv_copilot.service import CopilotService  # noqa: E402


def call(app, method, path, query=None, body=None):
    qs = parse_qs(query or "", keep_blank_values=True)
    raw = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
    return app.dispatch(Request(method, path, qs, {}, raw))


class FakeClock:
    def __init__(self, now=1_800_000_000):
        self.now = now

    def __call__(self):
        return self.now


class CopilotModelTests(unittest.TestCase):
    def test_normalize_messages_clamps_and_skips_bad_entries(self):
        raw = [None, "text", {"text": ""}, {"text": 123}, {"name": "A", "text": "  hi  "}]
        raw += [{"name": "B", "text": f"m{i}", "from": "player", "timeMs": i} for i in range(80)]
        raw += [{"name": "C" * 99, "text": "x" * 999, "from": "weird"}]
        msgs = normalize_messages(raw)
        self.assertEqual(len(msgs), 60)
        self.assertEqual(msgs[-1]["name"], "C" * 47 + "…")
        self.assertEqual(len(msgs[-1]["text"]), 400)
        self.assertNotIn("from", msgs[-1])
        self.assertEqual(msgs[0]["text"], "m21")
        with self.assertRaises(ValidationError):
            normalize_messages("nope")

    def test_analyze_chat_empty(self):
        res = analyze_chat([])
        self.assertEqual(res["messageCount"], 0)
        self.assertEqual(res["summary"], "最近没有可总结的聊天。")
        self.assertEqual(res["points"], ["最近没有可总结的聊天。"])
        self.assertEqual(res["questions"], [])
        self.assertEqual(res["stats"]["participantCount"], 0)

    def test_analyze_chat_participants_topics_questions(self):
        msgs = [
            {"name": "访客", "text": "有人知道灯塔怎么去吗？"},
            {"name": "小费箱", "from": "object", "text": "叮！小费箱收到了你投的 L$10，谢谢你！"},
            {"name": "Alice", "text": "灯塔在长椅北边，Hello from InRealm"},
            {"name": "访客", "text": "谢谢！灯塔远吗？"},
            {"name": "Bob", "text": "长椅那边就很好坐着看海"},
        ]
        res = analyze_chat(msgs)
        self.assertEqual(res["messageCount"], 5)
        self.assertEqual(res["participants"][0], {"name": "访客", "count": 2})
        self.assertEqual(len(res["participants"]), 4)
        self.assertEqual(res["stats"]["questionCount"], 2)
        self.assertEqual(res["stats"]["participantCount"], 4)
        self.assertIn("灯塔", res["topics"])
        self.assertIn("访客", res["summary"])
        self.assertIn("待回应", res["summary"])
        self.assertIn("灯塔远吗", res["summary"])
        self.assertEqual(len(res["questions"]), 2)
        self.assertEqual(res["questions"][0]["name"], "访客")
        self.assertEqual(res["kind"], "chat_summary")

    def test_analyze_chat_max_points_clamps(self):
        msgs = [{"name": "A", "text": "今天天气怎么样？"}, {"name": "B", "text": "灯塔真好看"}]
        self.assertEqual(len(analyze_chat(msgs, max_points=1)["points"]), 1)
        self.assertLessEqual(len(analyze_chat(msgs, max_points=99)["points"]), 5)
        self.assertGreaterEqual(len(analyze_chat(msgs, max_points=0)["points"]), 1)
        self.assertEqual(len(analyze_chat(msgs, max_points=True)["points"]), 3)

    def test_rank_interactions_orders_by_distance(self):
        inter = {
            "seats": [{"seatId": "bench_seat", "entity": "bench", "label": "观海长椅", "pos": [10, 0, 1.2]}],
            "touchables": [
                {"entity": "door", "label": "灯塔门", "pos": [2, 0, 1]},
                {"entity": "sign", "label": "路牌", "pos": [5, 1, 1]},
            ],
            "payTargets": [{"entity": "tip_jar", "label": "小费箱", "pos": [1, 0, 1]}],
        }
        res = rank_interactions({"pos": [0, 0, 1]}, inter)
        labels = [s["label"] for s in res["suggestions"]]
        self.assertEqual(labels, ["小费箱", "灯塔门", "路牌", "观海长椅"])
        self.assertEqual([s["rank"] for s in res["suggestions"]], [1, 2, 3, 4])
        self.assertEqual(res["suggestions"][0]["action"], "pay")
        self.assertEqual(res["suggestions"][0]["distance"], 1.0)
        self.assertEqual(res["suggestions"][3]["seatId"], "bench_seat")
        self.assertEqual(res["preferredAction"], "")
        self.assertIn("小费箱", res["summaryText"])

    def test_rank_interactions_prefers_intent(self):
        inter = {
            "seats": [{"seatId": "bench_seat", "entity": "bench", "label": "观海长椅", "pos": [10, 0, 0]}],
            "touchables": [{"entity": "door", "label": "灯塔门", "pos": [1, 0, 0]}],
            "payTargets": [{"entity": "tip_jar", "label": "小费箱", "pos": [2, 0, 0]}],
        }
        res = rank_interactions({"pos": [0, 0, 0]}, inter, intent="想找个座位坐下")
        self.assertEqual(res["preferredAction"], "sit")
        self.assertEqual(res["suggestions"][0]["action"], "sit")
        self.assertIn("匹配意图", res["suggestions"][0]["reason"])
        res = rank_interactions({"pos": [0, 0, 0]}, inter, intent="我要打赏")
        self.assertEqual(res["suggestions"][0]["action"], "pay")
        res = rank_interactions({"pos": [0, 0, 0]}, inter, intent="看看有什么可以 touch")
        self.assertEqual(res["suggestions"][0]["action"], "touch")
        # Unknown intent keeps distance order.
        self.assertEqual(rank_interactions({"pos": [0, 0, 0]}, inter, intent="随便")["preferredAction"], "")

    def test_rank_interactions_empty_skip_malformed_and_limits(self):
        res = rank_interactions({"pos": [0, 0, 0]}, {})
        self.assertEqual(res["suggestions"], [])
        self.assertEqual(res["summaryText"], "当前位置附近没有可推荐的交互点。")
        inter = {
            "seats": [{"seatId": "", "label": "bad"}, {"seatId": "s1", "pos": [1, 0, 0]}],
            "touchables": [
                {"entity": "a", "pos": [3, 0, 0]}, {"entity": "b", "pos": [1, 0, 0]},
                {"entity": "c", "pos": [2, 0, 0]}, {"entity": "no_pos", "label": "无坐标"},
                {"entity": "bad_pos", "pos": ["x", 0, 0]},
            ],
            "payTargets": "not-a-list",
        }
        res = rank_interactions({"pos": [0, 0, 0]}, inter, limit=99)
        self.assertEqual(len(res["suggestions"]), 4)
        self.assertEqual(res["suggestions"][0]["seatId"], "s1")
        self.assertEqual(len(rank_interactions({"pos": [0, 0, 0]}, inter, limit=1)["suggestions"]), 1)
        self.assertEqual(normalize_interactions(None), {"touchables": [], "seats": [], "payTargets": []})
        with self.assertRaises(ValidationError):
            normalize_interactions("nope")
        for bad_player in (None, {}, {"pos": [1]}, {"pos": [0, "x", 0]}, {"pos": [0, True, 0]}, {"pos": [0, float("nan"), 0]}):
            with self.assertRaises(ValidationError):
                rank_interactions(bad_player, inter)

    def test_all_suggestions_are_non_executed(self):
        inter = {"touchables": [{"entity": "a", "pos": [1, 0, 0]}]}
        for s in rank_interactions({"pos": [0, 0, 0]}, inter)["suggestions"]:
            self.assertIs(s["executed"], False)
            self.assertIn("不执行", s["hint"])


class CopilotServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wv-copilot-test-")
        self.clock = FakeClock()
        self.service = CopilotService(self.tmp, clock=self.clock)
        self.app = build_app(self.service, "0.1.0")

    def tearDown(self):
        self.service.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_summary_and_capabilities(self):
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "copilot.sqlite3")))
        self.assertEqual(self.service.summary_text(), "只读副驾 · 已分析 0 次 · 不执行任何动作")
        summ = self.service.summary()
        self.assertEqual(summ["readOnly"], True)
        self.assertEqual(summ["analyses"], 0)
        caps = self.service.capabilities()
        self.assertTrue(caps["readOnly"])
        for key in ("writesWorld", "writesWallet", "writesInventory", "executesActions", "callsLLM", "networkCalls"):
            self.assertIs(caps[key], False)
        self.assertEqual(caps["features"], ["summarize_chat", "recommend_interactions"])

    def test_summarize_persists_audit_and_flags(self):
        res = self.service.summarize({"messages": [{"name": "访客", "text": "灯塔怎么走？"}, {"name": "Alice", "text": "往北走"}]})
        self.assertTrue(res["ok"])
        self.assertTrue(res["readOnly"])
        self.assertFalse(res["executesActions"])
        self.assertEqual(res["analysisId"], 1)
        self.assertEqual(res["messageCount"], 2)
        self.assertEqual(len(res["digest"]), 16)
        self.assertEqual(self.service.summary_text(), "只读副驾 · 已分析 1 次 · 不执行任何动作")
        hist = self.service.history()
        self.assertEqual(hist["total"], 1)
        self.assertEqual(hist["analyses"][0]["kind"], "chat_summary")
        self.assertEqual(hist["analyses"][0]["inputCount"], 2)
        self.assertIn("访客", hist["analyses"][0]["summary"])
        # Isolated SQLite uses WAL + schema version.
        conn = sqlite3.connect(os.path.join(self.tmp, "copilot.sqlite3"))
        try:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "1")
        finally:
            conn.close()

    def test_recommend_persists_and_is_read_only(self):
        res = self.service.recommend({
            "player": {"pos": [0, 0, 23]},
            "interactions": {
                "seats": [{"seatId": "bench_seat", "entity": "bench_seat", "label": "观海长椅", "pos": [2.9, 1.1, 23.5]}],
                "touchables": [{"entity": "lighthouse", "label": "灯塔", "pos": [0, 6, 23]}],
                "payTargets": [{"entity": "tip_jar", "label": "小费箱", "pos": [5, 1, 23]}],
            },
            "intent": "找个座位",
        })
        self.assertTrue(res["ok"] and res["readOnly"])
        self.assertFalse(res["executesActions"])
        self.assertEqual(res["preferredAction"], "sit")
        self.assertEqual(res["suggestions"][0]["action"], "sit")
        self.assertEqual(res["suggestions"][0]["seatId"], "bench_seat")
        self.assertEqual(res["analysisId"], 1)
        hist = self.service.history(limit=1)
        self.assertEqual(hist["total"], 1)
        self.assertEqual(hist["analyses"][0]["kind"], "interaction_recommend")
        self.assertGreaterEqual(hist["analyses"][0]["suggestionCount"], 1)

    def test_bad_inputs_raise_ApiError(self):
        cases = [
            ("summarize", {"messages": "nope"}),
            ("summarize", "not-a-dict"),
            ("recommend", {"player": None, "interactions": {}}),
            ("recommend", {"player": {"pos": [0, 0, 0]}, "interactions": "bad"}),
        ]
        for method, payload in cases:
            with self.subTest(method=method, payload=payload):
                with self.assertRaises(ApiError) as ctx:
                    getattr(self.service, method)(payload)
                self.assertEqual(ctx.exception.status, 400)
                expected = "bad_json" if not isinstance(payload, dict) else "bad_request"
                self.assertEqual(ctx.exception.code, expected)

    def test_history_persists_across_restart(self):
        self.service.summarize({"messages": [{"name": "A", "text": "你好"}]})
        self.service.close()
        reopened = CopilotService(self.tmp, clock=self.clock)
        try:
            self.assertEqual(reopened.history()["total"], 1)
            self.assertEqual(reopened.summary()["analyses"], 1)
        finally:
            reopened.close()


class CopilotApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wv-copilot-api-")
        self.service = CopilotService(self.tmp, clock=FakeClock())
        self.app = build_app(self.service, "0.1.0")

    def tearDown(self):
        self.service.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_health_summary_capabilities(self):
        resp = call(self.app, "GET", "/health")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.payload["id"], "ai-copilot")
        self.assertIn("只读副驾", resp.payload["summary"])
        resp = call(self.app, "GET", "/capabilities")
        self.assertEqual(resp.status, 200)
        self.assertIs(resp.payload["readOnly"], True)
        self.assertIs(resp.payload["executesActions"], False)

    def test_summarize_recommend_and_history_endpoints(self):
        resp = call(self.app, "POST", "/copilot/summarize", body={
            "messages": [{"name": "访客", "text": "有人在吗？"}, {"name": "Bob", "text": "我在长椅这边"}],
        })
        self.assertEqual(resp.status, 200)
        self.assertTrue(resp.payload["ok"] and resp.payload["readOnly"])
        self.assertIn("待回应", resp.payload["summary"])
        resp = call(self.app, "POST", "/copilot/recommend", body={
            "player": {"pos": [0, 0, 0]},
            "interactions": {"seats": [{"seatId": "s1", "entity": "seat1", "label": "长椅", "pos": [3, 0, 0]}]},
        })
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.payload["suggestions"][0]["label"], "长椅")
        resp = call(self.app, "GET", "/copilot/history", query="limit=1")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.payload["total"], 2)
        self.assertEqual(len(resp.payload["analyses"]), 1)
        self.assertEqual(resp.payload["analyses"][0]["kind"], "interaction_recommend")
        self.assertEqual(call(self.app, "GET", "/summary").payload["analyses"], 2)

    def test_read_only_method_and_route_boundaries(self):
        self.assertEqual(call(self.app, "GET", "/copilot/summarize").status, 405)
        self.assertEqual(call(self.app, "POST", "/capabilities", body={}).status, 405)
        self.assertEqual(call(self.app, "POST", "/copilot/suggest-action", body={}).status, 404)
        self.assertEqual(call(self.app, "DELETE", "/copilot/history").status, 405)
        self.assertEqual(call(self.app, "DELETE", "/health").status, 405)
        methods = {(m, rx.pattern) for m, rx, _ in self.app.routes}
        self.assertEqual(methods, {
            ("GET", "^/health$"), ("GET", "^/summary$"), ("GET", "^/capabilities$"),
            ("POST", "^/copilot/summarize$"), ("POST", "^/copilot/recommend$"), ("GET", "^/copilot/history$"),
        })

    def test_bad_json_and_bad_query(self):
        self.assertEqual(call(self.app, "POST", "/copilot/summarize", body=b"{not json").status, 400)
        self.assertEqual(call(self.app, "POST", "/copilot/summarize", body=b"[1,2]").status, 400)
        resp = call(self.app, "GET", "/copilot/history", query="limit=0")
        self.assertEqual(resp.status, 400)
        self.assertEqual(resp.payload["error"], "bad_query")
        resp = call(self.app, "POST", "/copilot/recommend", body={"player": {"pos": [0, 0, 0]}})
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.payload["suggestions"], [])


    def test_recommend_with_live_sl_world_context(self):
        res = self.service.recommend({
            "player": {"pos": [0.0, 0.0, 0.0]},
            "interactions": {},
            "intent": "找个最近的椅子坐下",
            "slWorld": {
                "regionName": "Halosaur",
                "position": [120.0, 200.0, 50.0],
                "moneyBalance": 320,
                "objects": [
                    {"fullId": "obj-tip", "name": "Club Tip Jar", "pos": [121.0, 200.0, 50.0], "interactive": True},
                    {"fullId": "obj-chair", "name": "Lounge Sofa Chair", "pos": [123.0, 200.0, 50.0], "interactive": True},
                    {"fullId": "obj-door", "name": "Main Door", "pos": [122.0, 200.0, 50.0], "interactive": True},
                ],
                "avatars": [
                    {"id": "av-1", "name": "Alice Resident", "pos": [124.0, 200.0, 50.0]},
                ],
            },
        })
        self.assertTrue(res["ok"])
        self.assertTrue(res["readOnly"])
        self.assertFalse(res["executesActions"])
        self.assertEqual(res["source"], "sl_live")
        self.assertIn("Halosaur", res["regionSummary"])
        self.assertIn("L$320", res["regionSummary"])
        # Intent "坐下" must prioritize the chair over the closer tip jar
        self.assertEqual(res["suggestions"][0]["entity"], "obj-chair")
        self.assertEqual(res["suggestions"][0]["action"], "sit")

        # Intent "附近有哪些人" must prioritize avatar greeting
        res_people = self.service.recommend({
            "player": {"pos": [0.0, 0.0, 0.0]},
            "interactions": {},
            "intent": "附近有哪些人可以打招呼",
            "slWorld": {
                "regionName": "Halosaur",
                "position": [120.0, 200.0, 50.0],
                "objects": [
                    {"fullId": "obj-tip", "name": "Club Tip Jar", "pos": [121.0, 200.0, 50.0]},
                ],
                "avatars": [
                    {"id": "av-1", "name": "Alice Resident", "pos": [124.0, 200.0, 50.0]},
                ],
            },
        })
        self.assertEqual(res_people["suggestions"][0]["action"], "greet")
        self.assertEqual(res_people["suggestions"][0]["entity"], "av-1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
