"""HTTP surface of the inventory extension (mounted by webviewer-host at /ext/inventory)."""
from __future__ import annotations

from typing import Optional

try:
    from wv_ext import ExtensionApp
except ImportError:  # pragma: no cover
    raise

from .service import InventoryService


def _worn_flag(raw: Optional[str]) -> Optional[bool]:
    if raw is None or raw == "":
        return None
    low = raw.lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    from wv_ext import bad_request
    raise bad_request("bad_query", "worn must be 0 or 1")


def build_app(service: InventoryService, version: str, ext_id: str = "inventory") -> ExtensionApp:
    app = ExtensionApp(ext_id, version, service)

    @app.get("/tree")
    def tree(req):
        return service.tree()

    @app.get("/folders/<folder_id>")
    def folder(req, folder_id):
        return service.folder(folder_id)

    @app.get("/items")
    def items(req):
        return service.list_items(
            q=req.q("q"),
            folder=req.q("folder"),
            inventory_type=req.q("type") or req.q("inventoryType"),
            asset_type=req.q("assetType"),
            worn=_worn_flag(req.q("worn")),
            limit=req.q_int("limit", None, minimum=1, maximum=500),
            offset=req.q_int("offset", 0, minimum=0),
        )

    @app.get("/items/<item_id>")
    def item(req, item_id):
        return service.item(item_id)

    @app.get("/search")
    def search(req):
        return service.search(req.q("q", ""), limit=req.q_int("limit", None, minimum=1, maximum=500))

    @app.get("/worn")
    def worn(req):
        return service.worn()

    return app