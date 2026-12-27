"""Unit tests for the shared extension SDK (extensions/_sdk/wv_ext.py)."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from urllib.parse import parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
SDK_DIR = os.path.dirname(HERE)
if SDK_DIR not in sys.path:
    sys.path.insert(0, SDK_DIR)

import wv_ext  # noqa: E402
from wv_ext import ApiError, ExtensionApp, Request, bad_request, not_found, open_sqlite  # noqa: E402


class DummyService:
    def summary_text(self):
        return "dummy"

    def summary(self):
        return {"id": "dummy"}


class SoundnessTests(unittest.TestCase):
    def test_open_sqlite_enables_wal_and_normal_sync(self):
        tmp = tempfile.mkdtemp(prefix="wv-sdk-test-")
        try:
            path = os.path.join(tmp, "nested", "x.sqlite3")
            conn = open_sqlite(path)
            try:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 1)  # NORMAL
                self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
                conn.execute("CREATE TABLE t(a)")
                conn.execute("INSERT INTO t VALUES (1)")
                conn.commit()
                self.assertEqual(conn.execute("SELECT a FROM t").fetchone()["a"], 1)  # sqlite3.Row factory
            finally:
                conn.close()
            # WAL is persistent: reopening via raw sqlite3 reports wal as well
            raw = sqlite3.connect(path)
            try:
                self.assertEqual(raw.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertEqual(raw.execute("SELECT count(*) FROM t").fetchone()[0], 1)
            finally:
                raw.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_router_dispatch_and_errors(self):
        app = ExtensionApp("dummy", "9.9.9", DummyService())

        @app.get("/things/<thing_id>")
        def thing(req, thing_id):
            if thing_id == "boom":
                raise bad_request("bad_thing", "nope")
            if thing_id == "missing":
                raise not_found("unknown_thing", "gone")
            return {"id": thing_id, "q": req.q("q")}

        def call(method, path, query=""):
            return app.dispatch(Request(method, path, parse_qs(query, keep_blank_values=True), {}, b""))

        r = call("GET", "/health")
        self.assertEqual((r.status, r.payload["ok"], r.payload["id"], r.payload["version"]), (200, True, "dummy", "9.9.9"))
        r = call("GET", "/summary")
        self.assertEqual((r.status, r.payload), (200, {"id": "dummy"}))
        r = call("GET", "/things/abc", "q=1")
        self.assertEqual((r.status, r.payload), (200, {"id": "abc", "q": "1"}))
        r = call("GET", "/things/boom")
        self.assertEqual((r.status, r.payload["error"]), (400, "bad_thing"))
        r = call("GET", "/things/missing")
        self.assertEqual((r.status, r.payload["error"]), (404, "unknown_thing"))
        r = call("POST", "/things/abc")
        self.assertEqual((r.status, r.payload["error"]), (405, "method_not_allowed"))
        r = call("GET", "/nope")
        self.assertEqual((r.status, r.payload["error"]), (404, "not_found"))

    def test_query_helpers(self):
        req = Request("GET", "/x", parse_qs("n=7&flag=yes&bad=nope", keep_blank_values=True), {}, b"")
        self.assertEqual(req.q_int("n", minimum=1, maximum=10), 7)
        self.assertTrue(req.q_flag("flag"))
        self.assertIsNone(req.q_int("absent"))
        with self.assertRaises(ApiError) as ctx:
            req.q_int("bad")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (400, "bad_query"))
        with self.assertRaises(ApiError):
            req.q_int("n", maximum=5)
        bad_json = Request("POST", "/x", {}, {}, b"{not json")
        with self.assertRaises(ApiError) as ctx2:
            bad_json.json_body()
        self.assertEqual(ctx2.exception.code, "bad_json")
        not_object = Request("POST", "/x", {}, {}, b"[1,2]")
        with self.assertRaises(ApiError):
            not_object.json_body()
        self.assertEqual(Request("POST", "/x", {}, {}, b"").json_body(), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)