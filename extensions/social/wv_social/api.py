"""HTTP surface of the social extension (mounted at /ext/social)."""
from __future__ import annotations

from typing import Optional

from wv_ext import ExtensionApp, bad_request

from .service import SocialService


def _tri_flag(raw: Optional[str], name: str) -> Optional[bool]:
    if raw is None or raw == "":
        return None
    low = raw.lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise bad_request("bad_query", f"{name} must be 0 or 1")


def build_app(service: SocialService, version: str, ext_id: str = "social") -> ExtensionApp:
    app = ExtensionApp(ext_id, version, service)

    @app.get("/friends")
    def friends(req):
        return service.friends(online=_tri_flag(req.q("online"), "online"), q=req.q("q"))

    @app.get("/friends/<friend_id>")
    def friend(req, friend_id):
        return service.friend(friend_id)

    @app.get("/groups")
    def groups(req):
        return service.groups(q=req.q("q"))

    @app.get("/groups/<group_id>")
    def group(req, group_id):
        return service.group(group_id)

    @app.get("/ims")
    def ims(req):
        return service.ims(kind=req.q("kind"), unread=_tri_flag(req.q("unread"), "unread"))

    @app.get("/ims/<session_id>")
    def im(req, session_id):
        return service.im(session_id)

    return app