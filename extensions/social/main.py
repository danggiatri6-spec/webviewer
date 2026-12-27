#!/usr/bin/env python3
"""social extension — friends / groups directory sidecar (SL llimview + IM 的轻量 Web 对应).

Autostart extension: demonstrates "plug in at host boot" and that toggling it
off really kills the process group. Loopback only, token-protected.
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

EXT_ID = "social"
VERSION = os.environ.get("WV_EXT_VERSION", "0.1.0")
PORT = int(os.environ.get("WV_EXT_PORT", "0"))
TOKEN = os.environ.get("WV_EXT_TOKEN", "")

FRIENDS = [
    {"id": "f-001", "name": "林檎", "online": True, "region": "Coastal Demo", "status": "在海边散步"},
    {"id": "f-002", "name": "阿澈", "online": True, "region": "Coastal Demo", "status": "搭场景中"},
    {"id": "f-003", "name": "小满", "online": False, "region": "离线", "status": ""},
    {"id": "f-004", "name": "Mio", "online": True, "region": "InRealm HQ", "status": "AFK"},
    {"id": "f-005", "name": "老陈", "online": False, "region": "离线", "status": ""},
]
GROUPS = [
    {"id": "g-001", "name": "海边建造小组", "members": 12},
    {"id": "g-002", "name": "InRealm 测试群", "members": 34},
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
        online = sum(1 for f in FRIENDS if f["online"])
        if path == "/health":
            return self._send(200, {"ok": True, "id": EXT_ID, "version": VERSION, "summary": summary_text()})
        if path == "/summary":
            return self._send(200, {"friends": len(FRIENDS), "online": online, "groups": len(GROUPS)})
        if path == "/friends":
            rows = FRIENDS
            if (qs.get("online") or [""])[0] in ("1", "true"):
                rows = [f for f in rows if f["online"]]
            return self._send(200, {"total": len(rows), "friends": rows})
        if path == "/groups":
            return self._send(200, {"total": len(GROUPS), "groups": GROUPS})
        return self._send(404, {"error": "not_found"})

    def do_POST(self):
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        return self._send(405, {"error": "read_only"})


def summary_text():
    online = sum(1 for f in FRIENDS if f["online"])
    return f"{len(FRIENDS)} 位好友（{online} 在线）· {len(GROUPS)} 个群"


if __name__ == "__main__":
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"wv-ext {EXT_ID} v{VERSION} listening on 127.0.0.1:{httpd.server_address[1]}", flush=True)
    httpd.serve_forever()