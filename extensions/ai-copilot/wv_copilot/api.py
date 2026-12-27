"""HTTP surface of the ai-copilot extension (mounted at /ext/ai-copilot).

Read-only by construction: GET endpoints return metadata/history, POST
endpoints are stateless compute (summarize / recommend) that never touch the
host's world, wallet or inventory. No route enqueues or executes an action.
"""
from __future__ import annotations

from wv_ext import ExtensionApp

from .service import CopilotService


def build_app(service: CopilotService, version: str, ext_id: str = "ai-copilot") -> ExtensionApp:
    app = ExtensionApp(ext_id, version, service)

    @app.get("/capabilities")
    def capabilities(req):
        return service.capabilities()

    @app.post("/copilot/summarize")
    def summarize(req):
        return service.summarize(req.json_body())

    @app.post("/copilot/recommend")
    def recommend(req):
        return service.recommend(req.json_body())

    @app.get("/copilot/history")
    def history(req):
        limit = req.q_int("limit", default=20, minimum=1, maximum=100)
        return service.history(limit)

    return app
