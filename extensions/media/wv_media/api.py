"""HTTP surface of the media extension (mounted at /ext/media)."""
from __future__ import annotations

from wv_ext import ExtensionApp

from .service import MediaService


def build_app(service: MediaService, version: str, ext_id: str = "media") -> ExtensionApp:
    app = ExtensionApp(ext_id, version, service)

    @app.get("/streams")
    def streams(req):
        return service.streams(kind=req.q("kind"), parcel=req.q("parcel"), q=req.q("q"))

    @app.get("/streams/<stream_id>")
    def stream(req, stream_id):
        return service.stream(stream_id)

    @app.get("/now-playing")
    def now_playing(req):
        return service.playback()

    return app