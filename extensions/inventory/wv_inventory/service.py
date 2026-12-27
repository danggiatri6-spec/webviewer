"""InventoryService — query / browse rules on top of InventoryStore.

Implements the SL-shaped inventory use cases the Player HUD needs:
  * folder tree (rooted at root_inventory, like LLInventoryModel root)
  * folder detail (direct items + subfolders)
  * item listing with text / folder / type / worn filters
  * single item detail with resolved permissions + sale info
  * search across all items
  * current outfit ("worn") view
The service is thread-safe: all store access is serialised with an RLock.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Dict, List, Optional, Tuple

try:  # imported through the SDK path injected by webviewer-host
    from wv_ext import ApiError, bad_request, not_found
except ImportError:  # pragma: no cover - unit tests add _sdk to sys.path first
    raise

from .model import WEARABLE_SLOTS, Category, Item, Permissions, ValidationError, mask_to_names
from .seed import F_INBOX, INBOX_NAME, OWNER, default_library
from .store import InventoryStore

EXT_ID = "inventory"
INBOX_FOLDER_ID = F_INBOX


def _clip_utf8(text: str, limit: int) -> str:
    """Truncate to at most `limit` UTF-8 bytes without splitting a code point."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", errors="ignore")


def default_data_dir(ext_id: str = EXT_ID) -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "webviewer", "ext-data", ext_id)


class InventoryService:
    def __init__(self, data_dir: Optional[str] = None, auto_seed: bool = True, clock=time.time):
        self.data_dir = data_dir or default_data_dir()
        self._clock = clock
        self._lock = threading.RLock()
        self.store = InventoryStore(self.data_dir)
        if auto_seed and not self.store.is_seeded():
            categories, items, worn = default_library()
            self.store.seed(categories, items, worn, int(self._clock()))
        if auto_seed:
            # Databases seeded by an older version have no inbox yet; add it once.
            self.ensure_inbox()

    def close(self) -> None:
        with self._lock:
            self.store.close()

    # ---- internal loaders (caller holds lock) ----------------------------
    def _categories(self) -> List[Category]:
        return self.store.load_categories()

    def _items(self) -> List[Item]:
        return self.store.load_items()

    def _worn(self) -> Dict[str, int]:
        return self.store.load_worn()

    def _root(self, cats: List[Category]) -> Category:
        for c in cats:
            if c.folder_type == "root_inventory" or not c.parent_id:
                return c
        raise not_found("unknown_folder", "inventory has no root folder")

    def _find_folder(self, cats: List[Category], ref: str) -> Category:
        ref = (ref or "").strip()
        if not ref:
            raise not_found("unknown_folder", "folder is required")
        for c in cats:
            if c.id == ref:
                return c
        low = ref.casefold()
        matches = [c for c in cats if c.name.casefold() == low]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise bad_request("ambiguous_folder", f"folder name {ref!r} matches several folders; use the id")
        raise not_found("unknown_folder", f"unknown folder: {ref}")

    @staticmethod
    def _folder_json(c: Category) -> dict:
        out = c.to_dict()
        return out

    @staticmethod
    def _node(c: Category, children: List[dict], count: int) -> dict:
        kind = "folder"
        return {
            "id": c.id,
            "name": c.name,
            "type": kind,
            "folderType": c.folder_type,
            "folderTypeCode": c.folder_type_code,
            "folderTypeLabel": c.folder_type_label,
            "preferredType": c.preferred_type,
            "description": c.description,
            "count": count,
            "children": children,
        }

    # ---- summary ---------------------------------------------------------
    def summary_text(self) -> str:
        s = self.stats()
        return f"{s['folders']} 个文件夹 · {s['items']} 件物品 · {s['worn']} 件穿着中"

    def stats(self) -> dict:
        with self._lock:
            cats = self._categories()
            items = self._items()
            worn = self._worn()
        return {
            "folders": len(cats),
            "items": len(items),
            "worn": len(worn),
            "forSale": sum(1 for i in items if i.for_sale),
            "weightedItems": sum(1 for i in items if i.permissions is not None),
        }

    def summary(self) -> dict:
        with self._lock:
            cats = self._categories()
            root = self._root(cats)
            s = self.stats()
            worn_by_item = self._worn()
        return {
            "id": EXT_ID,
            "rootId": root.id,
            "folders": s["folders"],
            "items": s["items"],
            "worn": s["worn"],
            "forSale": s["forSale"],
            "text": self.summary_text(),
        }

    # ---- tree / folders --------------------------------------------------
    def tree(self) -> dict:
        with self._lock:
            cats = self._categories()
            items = self._items()
            root = self._root(cats)
        counts: Dict[str, int] = {}
        for it in items:
            counts[it.parent_id] = counts.get(it.parent_id, 0) + 1
        children: Dict[str, List[Category]] = {}
        ids = {c.id for c in cats}
        for c in cats:
            if c.id == root.id:
                continue
            parent = c.parent_id if c.parent_id in ids else root.id
            children.setdefault(parent, []).append(c)
        for lst in children.values():
            lst.sort(key=lambda c: (c.created_at, c.name.casefold()))

        def build(c: Category) -> dict:
            kids = [build(k) for k in children.get(c.id, [])]
            return self._node(c, kids, counts.get(c.id, 0))

        return {"root": build(root), "folders": len(cats), "items": len(items)}

    def folder(self, folder_id: str) -> dict:
        with self._lock:
            cats = self._categories()
            items = self._items()
            worn = self._worn()
            cat = self._find_folder(cats, folder_id)
        kids = sorted(
            (c for c in cats if c.parent_id == cat.id),
            key=lambda c: (c.created_at, c.name.casefold()),
        )
        direct = [i for i in items if i.parent_id == cat.id]
        out = cat.to_dict()
        out["parentId"] = cat.parent_id
        out["count"] = len(direct)
        out["children"] = [
            {
                "id": k.id, "name": k.name, "type": "folder",
                "folderType": k.folder_type, "folderTypeLabel": k.folder_type_label,
                "count": sum(1 for i in items if i.parent_id == k.id),
            }
            for k in kids
        ]
        out["items"] = [i.to_dict() for i in sorted(direct, key=lambda i: (i.created_at, i.name.casefold()))]
        out["wornIds"] = [i.id for i in direct if i.id in worn]
        return out

    # ---- items -----------------------------------------------------------
    def list_items(self, q: Optional[str] = None, folder: Optional[str] = None,
                   inventory_type: Optional[str] = None, asset_type: Optional[str] = None,
                   worn: Optional[bool] = None, limit: Optional[int] = None,
                   offset: int = 0) -> dict:
        with self._lock:
            cats = self._categories()
            items = self._items()
            worn_map = self._worn()
            folder_filter = self._find_folder(cats, folder).id if folder else None
        needle = (q or "").strip().casefold()
        result = []
        for it in items:
            if folder_filter and it.parent_id != folder_filter:
                continue
            if inventory_type and it.inventory_type != inventory_type.casefold():
                continue
            if asset_type and it.asset_type != asset_type.casefold():
                continue
            if worn is True and it.id not in worn_map:
                continue
            if worn is False and it.id in worn_map:
                continue
            if needle and needle not in it.name.casefold() and needle not in it.description.casefold():
                continue
            result.append(it)
        total = len(result)
        page = result[offset:] if limit is None else result[offset:offset + limit]
        return {
            "total": total,
            "count": len(page),
            "items": [i.to_dict() for i in page],
        }

    def item(self, item_id: str) -> dict:
        with self._lock:
            items = self._items()
            hit = next((i for i in items if i.id == item_id), None)
            if hit is None:
                raise not_found("unknown_item", f"unknown item: {item_id}")
            cats = self._categories()
            worn = self._worn()
            folder = next((c for c in cats if c.id == hit.parent_id), None)
        out = hit.to_dict(full=True)
        out["folder"] = (
            {"id": folder.id, "name": folder.name, "folderType": folder.folder_type} if folder else None
        )
        out["worn"] = hit.id in worn
        out["slot"] = self._slot_for(hit.id, worn)
        if hit.permissions is not None:
            out["rights"] = {
                "owner": mask_to_names(hit.permissions.effective_owner()),
                "everyone": mask_to_names(hit.permissions.effective_everyone()),
                "nextOwner": mask_to_names(hit.permissions.effective_next_owner()),
            }
        return out

    def _slot_for(self, item_id: str, worn: Dict[str, int]) -> Optional[str]:
        if item_id not in worn:
            return None
        return self.store.load_slots().get(item_id)

    def search(self, q: str, limit: Optional[int] = None) -> dict:
        if not (q or "").strip():
            raise bad_request("bad_query", "q is required")
        out = self.list_items(q=q, limit=limit)
        out["query"] = q
        return out

    # ---- worn (current outfit) ------------------------------------------
    def worn(self) -> dict:
        with self._lock:
            items = self._items()
            worn_map = self._worn()
            slots = self.store.load_slots()
        by_id = {i.id: i for i in items}
        order = {slot: idx for idx, slot in enumerate(WEARABLE_SLOTS)}
        entries = []
        for item_id, slot in slots.items():
            it = by_id.get(item_id)
            if it is None:
                continue
            entries.append({
                "slot": slot,
                "slotIndex": order.get(slot, len(order)),
                "wornAt": worn_map.get(item_id, 0),
                "item": it.to_dict(),
                "permissions": it.permissions.to_dict() if it.permissions else None,
            })
        entries.sort(key=lambda e: (e["slotIndex"], e["slot"]))
        return {"total": len(entries), "items": entries}

    # ---- inbox / Direct Delivery (received items) ------------------------
    def ensure_inbox(self) -> Category:
        """Return the avatar's Received Items folder (FT_INBOX), creating it if missing."""
        with self._lock:
            cats = self._categories()
            for c in cats:
                if c.folder_type == "inbox":
                    return c
            root = self._root(cats)
            inbox = Category(
                id=INBOX_FOLDER_ID, parent_id=root.id, name=INBOX_NAME, folder_type="inbox",
                preferred_type="", description="Direct Delivery / 商城购买到货目录", version=1,
                permissions=Permissions(creator=OWNER, owner=OWNER), created_at=int(self._clock()),
            )
            inbox.validate()
            self.store.insert_category(inbox)
            return inbox

    def receive_item(self, item: Item) -> dict:
        """Put an item delivered by Direct Delivery into Received Items.

        `item.parent_id` must be the inbox folder id (see `ensure_inbox()`);
        `item.id` is the id recorded by the deliverer (e.g. marketplace
        `inventoryItemId`). Raises ApiError 409 item_exists on duplicate ids,
        400 invalid_item when the SL model validation fails.
        """
        if item.permissions is None:
            # Direct Delivery hands the buyer full owner rights by default
            item.permissions = Permissions(creator=OWNER, owner=OWNER)
        try:
            item.validate()
        except ValidationError as err:
            raise ApiError(400, "invalid_item", str(err))
        with self._lock:
            inbox = self.ensure_inbox()
            if item.parent_id != inbox.id:
                raise ApiError(400, "invalid_item", f"received items must have parentId {inbox.id} (Received Items)")
            if any(i.id == item.id for i in self._items()):
                raise ApiError(409, "item_exists", f"item already in inventory: {item.id}")
            self.store.insert_item(item)
        out = self.item(item.id)
        out["receivedAt"] = item.created_at
        return out