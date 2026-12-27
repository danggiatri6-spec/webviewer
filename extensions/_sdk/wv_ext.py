"""Shared runtime for WebViewer extension sidecars (webviewer-ext/1).

Every optional SL module in `extensions/<id>/` is a small standalone process
supervised by webviewer-host. This SDK keeps the process-level contract in one
place so each module only contains its own domain model:

  * binds 127.0.0.1:$WV_EXT_PORT, requires X-WV-Ext-Token ($WV_EXT_TOKEN)
  * GET /health -> {"ok": true, "id": ..., "version": ..., "summary": ...}
  * tiny pattern router  ("/items/<item_id>") with JSON errors
    {"error": "<code>", "message": "..."} (400/401/404/405/500)
  * GET /summary handled by the module service
  * clean shutdown on SIGTERM / SIGINT (host's disable path)

Import path: webviewer-host injects extensions/_sdk into PYTHONPATH; unit tests
add it explicitly.
"""
from __future__ import annotations

import json
import os
import re
import signal
import sqlite3
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

MAX_BODY_BYTES = 64 * 1024


def open_sqlite(path, timeout=5.0, check_same_thread=False):
    """Open an extension-local SQLite connection tuned for sidecar lifecycle.

    Sidecars can be SIGTERM/SIGKILL-ed by the host at any moment, so every
    module opens its database through this helper:
      * journal_mode=WAL   — readers never block the writer; a killed process
                             leaves a recoverable -wal file instead of a torn db
      * synchronous=NORMAL — durable enough for WAL, far fewer fsyncs on kill
      * busy_timeout=5000  — short grace period instead of immediate lock errors
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=timeout, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


class ApiError(Exception):
    """Raised by handlers; serialized as {"error": code, "message": message}."""

    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message or code


def not_found(code: str = "not_found", message: str = "resource not found") -> ApiError:
    return ApiError(404, code, message)


def bad_request(code: str, message: str) -> ApiError:
    return ApiError(400, code, message)


class Request:
    """Normalized request passed to handlers."""

    def __init__(self, method, path, query, headers, body):
        self.method = method
        self.path = path
        self.query = query  # dict[str, list[str]]
        self.headers = headers
        self.body = body

    def q(self, key, default=None):
        values = self.query.get(key)
        return values[0] if values else default

    def q_flag(self, key, default=False):
        raw = self.q(key)
        if raw is None or raw == "":
            return default
        return str(raw).lower() in ("1", "true", "yes", "on")

    def q_int(self, key, default=None, minimum=None, maximum=None):
        raw = self.q(key)
        if raw is None or raw == "":
            return default
        try:
            value = int(raw)
        except ValueError:
            raise bad_request("bad_query", f"{key} must be an integer")
        if minimum is not None and value < minimum:
            raise bad_request("bad_query", f"{key} must be >= {minimum}")
        if maximum is not None and value > maximum:
            raise bad_request("bad_query", f"{key} must be <= {maximum}")
        return value

    def json_body(self):
        if not self.body:
            return {}
        try:
            doc = json.loads(self.body.decode("utf-8"))
        except Exception:
            raise bad_request("bad_json", "request body is not valid JSON")
        if not isinstance(doc, dict):
            raise bad_request("bad_json", "request body must be a JSON object")
        return doc


class Response:
    def __init__(self, payload=None, status=200, content_type="application/json; charset=utf-8", headers=None):
        self.status = status
        self.payload = payload
        self.content_type = content_type
        self.headers = headers or {}


def ok(payload, status=200, **headers):
    return Response(payload, status=status, headers=headers)


class ExtensionApp:
    """Registry + dispatcher for one extension module."""

    def __init__(self, ext_id, version, service):
        self.ext_id = ext_id
        self.version = version
        self.service = service
        self.routes = []  # list of (method, compiled_regex, handler)
        self._register("GET", "/health", self._handle_health)
        self._register("GET", "/summary", self._handle_summary)

    # -- registration -----------------------------------------------------
    def _register(self, method, pattern, handler):
        regex = self._compile(pattern)
        self.routes.append((method.upper(), regex, handler))

    def get(self, pattern):
        def deco(fn):
            self._register("GET", pattern, fn)
            return fn
        return deco

    def post(self, pattern):
        def deco(fn):
            self._register("POST", pattern, fn)
            return fn
        return deco

    @staticmethod
    def _compile(pattern):
        # "/folders/<folder_id>" -> ^/folders/(?P<folder_id>[^/]+)$
        out = []
        pos = 0
        for m in re.finditer(r"<([a-zA-Z_][a-zA-Z0-9_]*)>", pattern):
            out.append(re.escape(pattern[pos:m.start()]))
            out.append(f"(?P<{m.group(1)}>[^/]+)")
            pos = m.end()
        out.append(re.escape(pattern[pos:]))
        return re.compile("^" + "".join(out) + "$")

    # -- built-in endpoints ----------------------------------------------
    def _handle_health(self, req, **params):
        return ok({
            "ok": True,
            "id": self.ext_id,
            "version": self.version,
            "api": "webviewer-ext/1",
            "summary": self.service.summary_text(),
        })

    def _handle_summary(self, req, **params):
        return ok(self.service.summary())

    # -- dispatch ---------------------------------------------------------
    def dispatch(self, req):
        """Return a Response; never raises."""
        try:
            path_matched = []
            for method, regex, handler in self.routes:
                m = regex.match(req.path)
                if not m:
                    continue
                path_matched.append(method)
                if method == req.method:
                    params = {k: unquote(v) for k, v in m.groupdict().items()}
                    result = handler(req, **params)
                    if isinstance(result, Response):
                        return result
                    return ok(result)
            if path_matched:
                raise ApiError(405, "method_not_allowed", f"{req.method} not allowed for {req.path}")
            raise ApiError(404, "not_found", f"unknown endpoint: {req.path}")
        except ApiError as err:
            return Response({"error": err.code, "message": err.message}, status=err.status)
        except Exception as err:  # noqa: BLE001 - report as 500, keep details in log
            traceback.print_exc(file=sys.stderr)
            return Response({"error": "internal_error", "message": type(err).__name__}, status=500)

    # -- process bootstrap ------------------------------------------------
    def run(self):
        port = int(os.environ.get("WV_EXT_PORT", "0"))
        token = os.environ.get("WV_EXT_TOKEN", "")
        ext_id = os.environ.get("WV_EXT_ID", self.ext_id)
        app = self

        class Handler(BaseHTTPRequestHandler):
            server_version = f"wv-ext-{app.ext_id}/{app.version}"
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                sys.stderr.write("[ext:%s] %s\n" % (app.ext_id, fmt % args))

            def _send(self, resp: Response):
                if isinstance(resp.payload, (bytes, bytearray)):
                    body = bytes(resp.payload)
                elif resp.payload is None:
                    body = b""
                else:
                    body = json.dumps(resp.payload, ensure_ascii=False).encode("utf-8")
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if resp.status == 401:
                    self.send_header("WWW-Authenticate", "X-WV-Ext-Token")
                for k, v in resp.headers.items():
                    self.send_header(k, str(v))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _read_body(self):
                try:
                    length = int(self.headers.get("Content-Length", "0") or "0")
                except ValueError:
                    raise ApiError(400, "bad_length", "invalid Content-Length")
                if length < 0 or length > MAX_BODY_BYTES:
                    raise ApiError(413, "payload_too_large", "request body too large")
                return self.rfile.read(length) if length > 0 else b""

            def _handle(self):
                if token and self.headers.get("X-WV-Ext-Token", "") != token:
                    self._send(Response({"error": "unauthorized", "message": "missing or invalid X-WV-Ext-Token"}, status=401))
                    return
                parts = urlsplit(self.path)
                try:
                    body = self._read_body()
                except ApiError as err:
                    self._send(Response({"error": err.code, "message": err.message}, status=err.status))
                    return
                req = Request(
                    method="GET" if self.command == "HEAD" else self.command,
                    path=parts.path,
                    query=parse_qs(parts.query, keep_blank_values=True),
                    headers={k.lower(): v for k, v in self.headers.items()},
                    body=body,
                )
                self._send(app.dispatch(req))

            do_GET = _handle
            do_POST = _handle
            do_HEAD = _handle
            do_PUT = _handle
            do_DELETE = _handle
            do_PATCH = _handle

        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        httpd.daemon_threads = True
        httpd.allow_reuse_address = True

        def _stop(signum, frame):  # noqa: ARG001
            raise SystemExit(0)

        try:
            signal.signal(signal.SIGTERM, _stop)
            signal.signal(signal.SIGINT, _stop)
        except ValueError:
            pass  # not in main thread (unit tests importing this module)

        print(f"wv-ext {ext_id} v{self.version} listening on 127.0.0.1:{httpd.server_address[1]}", flush=True)
        try:
            httpd.serve_forever(poll_interval=0.25)
        except (KeyboardInterrupt, SystemExit):
            pass
        finally:
            httpd.server_close()