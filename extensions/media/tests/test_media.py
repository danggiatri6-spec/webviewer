"""Unit tests for the media extension (wv_media)."""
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

from wv_media.api import build_app  # noqa: E402
from wv_media.model import MediaStream, PlaybackState, ValidationError  # noqa: E402
from wv_media.seed import STREAM_IDS  # noqa: E402
from wv_media.service import MediaService  # noqa: E402

EXPECTED_SUMMARY = "3 条媒体流 · 正在播放「潮声电台 · Lo-fi」"


def call(app, method, path, query=None):
    qs = parse_qs(query or "", keep_blank_values=True)
    return app.dispatch(Request(method, path, qs, {}, b""))


class FakeClock:
    def __init__(self, now=1_800_000_000):
        self.now = now

    def __call__(self):
        return self.now


def make_stream(**kw):
    base = dict(id=STREAM_IDS[0], title="潮声电台", parcel="Coastal Demo", url="https://stream.example.invalid/a")
    base.update(kw)
    return MediaStream(**base)


class MediaModelTests(unittest.TestCase):
    def test_valid_stream(self):
        make_stream().validate()
        s = make_stream(kind="media_on_prim", controls="mini", auto_play=True, auto_zoom=True, width=1024, height=512)
        s.validate()
        doc = s.to_dict()
        self.assertEqual(doc["width"], 1024)
        self.assertTrue(doc["autoZoom"])
        self.assertEqual(doc["controls"], "mini")

    def test_invalid_fields(self):
        bad = [
            dict(id="bad"),
            dict(title=""),
            dict(parcel=""),
            dict(url="ftp://example.com/x"),
            dict(url=""),
            dict(home_url="not a url"),
            dict(kind="video"),
            dict(volume=1.5),
            dict(volume=-0.1),
            dict(volume=True),
            dict(controls="fullscreen"),
            dict(width=-1),
            dict(height=99999),
        ]
        for kw in bad:
            with self.subTest(kw=kw):
                with self.assertRaises(ValidationError):
                    make_stream(**kw).validate()

    def test_dict_hides_prim_fields_for_parcel_audio(self):
        doc = make_stream().to_dict()
        self.assertNotIn("width", doc)
        self.assertNotIn("homeUrl", doc)
        self.assertIn("autoPlay", doc)

    def test_playback_clock(self):
        p = PlaybackState(stream_id=STREAM_IDS[0], playing=True, elapsed_base=10, started_at=1000)
        self.assertEqual(p.elapsed(1000), 10)
        self.assertEqual(p.elapsed(1005), 15)
        p.playing = False
        self.assertEqual(p.elapsed(2000), 10)
        # clock never moves backwards
        p.playing = True
        self.assertEqual(p.elapsed(900), 10)


class MediaServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wv-media-test-")
        self.clock = FakeClock()
        self.service = MediaService(self.tmp, clock=self.clock)
        self.app = build_app(self.service, "0.2.0")

    def tearDown(self):
        self.service.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def get(self, path, query=None):
        resp = call(self.app, "GET", path, query)
        return resp.status, resp.payload

    def test_seeded_once_and_persisted(self):
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "media.sqlite3")))
        self.assertEqual(self.service.summary_text(), EXPECTED_SUMMARY)
        self.clock.now += 30
        again = MediaService(self.tmp, clock=self.clock)
        try:
            # playback started 42s before seeding and keeps counting across restarts
            resp = call(build_app(again, "0.2.0"), "GET", "/now-playing")
            status, body = resp.status, resp.payload
            self.assertEqual(status, 200)
            self.assertTrue(body["playing"])
            self.assertEqual(body["elapsedSec"], 72)
            self.assertEqual(again.summary()["streams"], 3)
        finally:
            again.close()

    def test_summary_health(self):
        status, body = self.get("/summary")
        self.assertEqual(status, 200)
        self.assertEqual((body["streams"], body["parcelStreams"], body["mediaEntries"]), (3, 2, 1))
        self.assertTrue(body["playing"])
        self.assertEqual(body["nowPlaying"], "潮声电台 · Lo-fi")
        self.assertEqual(body["text"], EXPECTED_SUMMARY)
        status, body = self.get("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["id"], "media")
        self.assertEqual(body["summary"], EXPECTED_SUMMARY)

    def test_now_playing_advances(self):
        status, body = self.get("/now-playing")
        self.assertEqual(status, 200)
        self.assertEqual(body["streamId"], STREAM_IDS[0])
        self.assertEqual(body["title"], "潮声电台 · Lo-fi")
        self.assertTrue(body["playing"])
        self.assertEqual(body["elapsedSec"], 42)
        self.assertEqual(body["stream"]["genre"], "Lo-fi")
        self.assertFalse(body["muted"])
        self.clock.now += 8
        status, body = self.get("/now-playing")
        self.assertEqual(body["elapsedSec"], 50)
        self.assertNotIn("width", body["stream"])

    def test_streams_filters(self):
        status, body = self.get("/streams")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 3)
        self.assertEqual([s["id"] for s in body["streams"]], STREAM_IDS)
        self.assertTrue(body["streams"][0]["active"])
        self.assertFalse(body["streams"][1]["active"])
        status, body = self.get("/streams", "kind=media_on_prim")
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["streams"][0]["title"], "木吉他指弹")
        self.assertEqual(body["streams"][0]["controls"], "standard")
        self.assertIn("homeUrl", body["streams"][0])
        status, body = self.get("/streams", "kind=parcel_audio")
        self.assertEqual(body["total"], 2)
        status, body = self.get("/streams", "parcel=Coastal%20Demo")
        self.assertEqual(body["total"], 1)
        status, body = self.get("/streams", "q=舞曲")
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["streams"][0]["title"], "SL 经典舞曲")
        status, body = self.get("/streams", "q=acoustic")
        self.assertEqual(body["total"], 1)

    def test_stream_detail(self):
        status, body = self.get(f"/streams/{STREAM_IDS[0]}")
        self.assertEqual(status, 200)
        self.assertTrue(body["active"])
        self.assertTrue(body["playing"])
        self.assertEqual(body["elapsedSec"], 42)
        self.assertEqual(body["volume"], 0.6)
        status, body = self.get(f"/streams/{STREAM_IDS[1]}")
        self.assertEqual(status, 200)
        self.assertFalse(body["active"])
        self.assertFalse(body["playing"])
        self.assertNotIn("elapsedSec", body)
        status, body = self.get("/streams/51000000-0000-4000-8000-000000000099")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "unknown_stream")

    def test_http_contract(self):
        resp = call(self.app, "POST", "/streams")
        self.assertEqual(resp.status, 405)
        self.assertEqual(resp.payload["error"], "method_not_allowed")
        resp = call(self.app, "GET", "/missing")
        self.assertEqual(resp.status, 404)

    def test_summary_when_not_playing(self):
        state = self.service.store.load_playback()
        state.playing = False
        self.service.store.save_playback(state, self.clock.now)
        self.assertEqual(self.service.summary_text(), "3 条媒体流 · 当前未播放")
        self.assertFalse(self.service.summary()["playing"])
        status, body = self.get("/now-playing")
        self.assertFalse(body["playing"])
        self.assertEqual(body["elapsedSec"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)