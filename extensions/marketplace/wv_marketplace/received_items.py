"""InventoryReceipts — write a Direct Delivery item into the inventory extension.

Marketplace owns the order/delivery ledger; inventory owns the avatar's
library. When a delivery completes, marketplace hands the new item (same UUID
as `delivery.inventory_item_id`) to the inventory sidecar's Received Items
folder (FT_INBOX, folderType=inbox).

Both sidecars are local processes sharing one SQLite file in WAL mode, so the
write is safe even while the inventory sidecar is serving reads: SQLite
serialises writers (busy_timeout=5000) and inventory loads fresh rows on every
request. If the inventory module/database cannot be reached the bridge raises
`InventoryBridgeError`; the caller records `inventorySynced=false` and keeps
the delivery itself delivered, so a broken inventory never rolls back a paid
order.

Layout contract: `<ext-data-root>/<ext-id>/<ext-id>.sqlite3`; the inventory
data dir is the sibling of the marketplace data dir unless
`WV_MARKETPLACE_INVENTORY_DIR` overrides it.
"""
from __future__ import annotations

import os
import sys
import uuid
from typing import Optional

# SL listing category -> (LLAssetType, LLInventoryType) for the received item
CATEGORY_TO_INVENTORY = {
    "avatars": ("object", "object"),
    "skins": ("bodypart", "wearable"),
    "shapes": ("bodypart", "wearable"),
    "cosmetics": ("clothing", "wearable"),
    "furniture": ("object", "object"),
}
DEFAULT_TYPES = ("object", "object")


class InventoryBridgeError(Exception):
    """Raised when the delivery could not be written into the inventory library."""


def _clip(text: str, limit_bytes: int) -> str:
    raw = (text or "").encode("utf-8")
    if len(raw) <= limit_bytes:
        return text or ""
    return raw[:limit_bytes].decode("utf-8", errors="ignore")


def default_inventory_dir(marketplace_data_dir: str) -> str:
    """Sibling `inventory` dir next to the marketplace data dir (or env override)."""
    env = os.environ.get("WV_MARKETPLACE_INVENTORY_DIR")
    if env:
        return env
    return os.path.join(os.path.dirname(os.path.abspath(marketplace_data_dir)), "inventory")


def _inventory_module_dir() -> Optional[str]:
    """Locate extensions/inventory (source tree next to this module or WV_EXT_DIR sibling)."""
    candidates = []
    ext_dir = os.environ.get("WV_EXT_DIR")
    if ext_dir:
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(ext_dir)), "inventory"))
    here = os.path.dirname(os.path.abspath(__file__))  # extensions/marketplace/wv_marketplace
    candidates.append(os.path.join(os.path.dirname(os.path.dirname(here)), "inventory"))
    for c in candidates:
        if os.path.isfile(os.path.join(c, "wv_inventory", "service.py")):
            return c
    return None


class InventoryReceipts:
    """Best-effort bridge: marketplace delivery -> inventory Received Items."""

    def __init__(self, inventory_dir: str, module_dir: Optional[str] = None):
        self.inventory_dir = inventory_dir
        self.module_dir = module_dir

    def receive(self, *, item_id: str, name: str, description: str, category: str,
                created_at: int) -> dict:
        module_dir = self.module_dir or _inventory_module_dir()
        if not module_dir:
            raise InventoryBridgeError("inventory extension source not found")
        if module_dir not in sys.path:
            sys.path.insert(0, module_dir)
        try:
            from wv_inventory.model import Item
            from wv_inventory.seed import OWNER
            from wv_inventory.service import InventoryService
        except Exception as err:  # noqa: BLE001 - bridge degrades on import problems
            raise InventoryBridgeError(f"cannot import inventory module: {err}") from err
        asset_type, inventory_type = CATEGORY_TO_INVENTORY.get(category, DEFAULT_TYPES)
        try:
            svc = InventoryService(self.inventory_dir)
        except Exception as err:  # noqa: BLE001 - e.g. data dir unwritable
            raise InventoryBridgeError(f"cannot open inventory store: {err}") from err
        try:
            inbox = svc.ensure_inbox()
            item = Item(
                id=item_id, parent_id=inbox.id, name=_clip(name, 63),
                asset_id=str(uuid.uuid4()), asset_type=asset_type, inventory_type=inventory_type,
                description=_clip(description, 127), created_at=int(created_at),
                permissions=None,  # inventory.receive_item assigns full owner rights
            )
            out = svc.receive_item(item)
            return {"itemId": out["id"], "folderId": inbox.id, "folderName": inbox.name,
                    "assetType": asset_type, "inventoryType": inventory_type}
        except Exception as err:  # noqa: BLE001 - surface inventory errors to the caller
            raise InventoryBridgeError(f"{type(err).__name__}: {getattr(err, 'message', str(err))}") from err
        finally:
            svc.close()