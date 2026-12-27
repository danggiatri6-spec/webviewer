#!/usr/bin/env python3
"""media extension — parcel audio / media stream directory (SL llaudio + media_plugins 的轻量 Web 对应)."""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

EXT_ID = "media"
VERSION = os.environ.get("WV_EXT_VERSION", "0.1.0")
PORT = int(os.environ.get("WV_EXT_PORT", "0"))
TOKEN = os.environ.get("WV_EXT_TOKEN", "")

STREAMS = [
    {"id": "s-001", "parcel": "Coastal Demo", "title": "潮声电台 · Lo-fi", "url": "https://stream.example.invalid/coastal-lofi", "genre": "Lo-fi", "volume": 0.6},
    {"id": "s-002", "parcel": "登记处广场", "title": "SL 经典舞曲", "url": "https://stream.example.invalid/plaza-dance", "genre": "Dance", "volume": 0.4},
    {"id": "s-003", "parcel": "创作者市集", "title": "木吉他指弹", "url": "https://stream.example.invalid/market-guitar", "genre": "Acoustic", "volume": 0.5},
]
NOW_PLAYING = {"streamId": "s-001", "title": "潮声电台 · Lo-fi", "elapsedSec": 42, "playing": True}


class Handler(BaseHTTPRequestHandler):
    server_version = f"wv-ext-{EXT_ID}/{VERSION}"

    def log_message(self, fmt, *args):
        sys.stderr.write("[ext:%s] %s\n" % (EXT_ID, fmt % args))

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        return not TOKEN or self.headers.get("X-WV-Ext-Token", "") == TOKEN

    def do_GET(self):
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        path = urlsplit(self.path).path
        if path == "/health":
            return self._send(200, {"ok": True, "id": EXT_ID, "version": VERSION, "summary": summary_text()})
        if path == "/summary":
            return self._send(200, {"streams": len(STREAMS), "nowPlaying": NOW_PLAYING["title"]})
        if path == "/streams":
            return self._send(200, {"total": len(STREAMS), "streams": STREAMS})
        if path == "/now-playing":
            return self._send(200, NOW_PLAYING)
        return self._send(404, {"error": "not_found"})

    def do_POST(self):
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        return self._send(405, {"error": "read_only"})


def summary_text():
    return f"{len(STREAMS)} 条媒体流 · 正在播放「{NOW_PLAYING['title']}」"


if __name__ == "__main__":
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"wv-ext {EXT_ID} v{VERSION} listening on 127.0.0.1:{httpd.server_address[1]}", flush=True)
    httpd.serve_forever()