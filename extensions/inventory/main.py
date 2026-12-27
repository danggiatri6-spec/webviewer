#!/usr/bin/env python3
"""inventory extension — read-only inventory sidecar (SL llinventory 的轻量 Web 对应).

Spawned and supervised by webviewer-host as its own process group. Reads the
loopback port and secret token from WV_EXT_PORT / WV_EXT_TOKEN; answers only
on 127.0.0.1 and requires X-WV-Ext-Token on every request.
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

EXT_ID = "inventory"
VERSION = os.environ.get("WV_EXT_VERSION", "0.1.0")
PORT = int(os.environ.get("WV_EXT_PORT", "0"))
TOKEN = os.environ.get("WV_EXT_TOKEN", "")

FOLDERS = ["Clothes", "Objects", "Notecards", "Landmarks"]
ITEMS = [
    {"id": "inv-001", "name": "亚麻衬衫（米色）", "type": "wearable", "folder": "Clothes", "worn": True},
    {"id": "inv-002", "name": "帆布鞋（白色）", "type": "wearable", "folder": "Clothes", "worn": True},
    {"id": "inv-003", "name": "灯芯绒外套", "type": "wearable", "folder": "Clothes", "worn": False},
    {"id": "inv-004", "name": "折叠露营椅", "type": "object", "folder": "Objects", "worn": False},
    {"id": "inv-005", "name": "炭火小烤炉", "type": "object", "folder": "Objects", "worn": False},
    {"id": "inv-006", "name": "海边场景搭建笔记", "type": "notecard", "folder": "Notecards", "worn": False},
    {"id": "inv-007", "name": "灯塔集合点", "type": "landmark", "folder": "Landmarks", "worn": False},
    {"id": "inv-008", "name": "码头签到点", "type": "landmark", "folder": "Landmarks", "worn": False},
]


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
        parts = urlsplit(self.path)
        path = parts.path
        qs = parse_qs(parts.query)
        if path == "/health":
            return self._send(200, {"ok": True, "id": EXT_ID, "version": VERSION, "summary": summary_text()})
        if path == "/summary":
            return self._send(200, {"total": len(ITEMS), "folders": FOLDERS, "worn": sum(1 for i in ITEMS if i["worn"])})
        if path == "/items":
            items = ITEMS
            folder = (qs.get("folder") or [""])[0]
            q = (qs.get("q") or [""])[0].strip().lower()
            if folder:
                items = [i for i in items if i["folder"] == folder]
            if q:
                items = [i for i in items if q in i["name"].lower()]
            return self._send(200, {"total": len(items), "items": items})
        return self._send(404, {"error": "not_found"})

    def do_POST(self):
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        return self._send(405, {"error": "read_only"})


def summary_text():
    return f"{len(ITEMS)} 件物品 · {len(FOLDERS)} 个文件夹"


if __name__ == "__main__":
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"wv-ext {EXT_ID} v{VERSION} listening on 127.0.0.1:{httpd.server_address[1]}", flush=True)
    httpd.serve_forever()