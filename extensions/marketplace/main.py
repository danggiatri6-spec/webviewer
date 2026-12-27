#!/usr/bin/env python3
"""marketplace extension — read-only SL Marketplace listings sidecar (economy 浏览面板的轻量 Web 对应)."""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

EXT_ID = "marketplace"
VERSION = os.environ.get("WV_EXT_VERSION", "0.1.0")
PORT = int(os.environ.get("WV_EXT_PORT", "0"))
TOKEN = os.environ.get("WV_EXT_TOKEN", "")

LISTINGS = [
    {"id": "m-001", "title": "Skins-Bundle-And-Shape", "price": 1600, "currency": "L$", "seller": "Atelier Miku", "rating": 4.8},
    {"id": "m-002", "title": "Summer Skin Pack", "price": 560, "currency": "L$", "seller": "Atelier Miku", "rating": 4.6},
    {"id": "m-003", "title": "Avatar Shape Pack", "price": 360, "currency": "L$", "seller": "Atelier Miku", "rating": 4.7},
    {"id": "m-004", "title": "Matte Lipstick Set", "price": 180, "currency": "L$", "seller": "Atelier Miku", "rating": 4.9},
    {"id": "m-005", "title": "Island Hammock", "price": 240, "currency": "L$", "seller": "Driftwood Co.", "rating": 4.5},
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
            prices = [l["price"] for l in LISTINGS]
            return self._send(200, {"listings": len(LISTINGS), "minPrice": min(prices), "maxPrice": max(prices)})
        if path == "/listings":
            rows = LISTINGS
            q = (qs.get("q") or [""])[0].strip().lower()
            if q:
                rows = [l for l in rows if q in l["title"].lower()]
            if qs.get("maxPrice"):
                try:
                    cap = int(qs["maxPrice"][0])
                    rows = [l for l in rows if l["price"] <= cap]
                except ValueError:
                    return self._send(400, {"error": "bad_maxPrice"})
            return self._send(200, {"total": len(rows), "listings": rows})
        return self._send(404, {"error": "not_found"})

    def do_POST(self):
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        return self._send(405, {"error": "read_only"})


def summary_text():
    prices = [l["price"] for l in LISTINGS]
    return f"{len(LISTINGS)} 件挂牌 · L${min(prices)}–L${max(prices)}"


if __name__ == "__main__":
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"wv-ext {EXT_ID} v{VERSION} listening on 127.0.0.1:{httpd.server_address[1]}", flush=True)
    httpd.serve_forever()