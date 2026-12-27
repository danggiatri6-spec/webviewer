"""Second Life inventory skeleton tree & FetchInventoryDescendents2 CAPS client.

Matches the official Second Life viewer `llinventorymodel.cpp` / `llaisapi.cpp`:
  - Builds the folder tree from `inventory-root` + `inventory-skeleton` returned
    by `login.cgi`.
  - Fetches folder contents on demand via the `FetchInventoryDescendents2` CAPS
    endpoint (LLSD XML POST) with per-folder TTL caching.
  - Never logs or exposes CAPS URLs or session credentials.
"""
from __future__ import annotations

import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable

from . import llsd

# Official Second Life LLFolderType::EType mapping (subset of standard system folders).
SL_FOLDER_TYPES: dict[int, str] = {
    -1: "none",
    0: "texture",
    1: "sound",
    2: "callingcard",
    3: "landmark",
    5: "clothing",
    6: "object",
    7: "notecard",
    8: "root_inventory",
    10: "lsl_script",
    13: "bodypart",
    14: "trash",
    15: "snapshot",
    16: "lost_and_found",
    20: "animation",
    21: "gesture",
    23: "favorites",
    24: "ensemble_start",
    46: "current_outfit",
    47: "outfit",
    48: "my_outfits",
    49: "mesh",
    50: "inbox",
    51: "outbox",
    52: "basic_root",
    53: "marketplace_listings",
    54: "marketplace_stock",
    55: "marketplace_version",
    56: "settings",
    57: "material",
}

SL_INVENTORY_TYPES: dict[int, str] = {
    -1: "unknown",
    0: "texture",
    1: "sound",
    2: "callingcard",
    3: "landmark",
    6: "object",
    7: "notecard",
    8: "category",
    9: "root_category",
    10: "lsl",
    15: "snapshot",
    17: "attachment",
    18: "wearable",
    19: "animation",
    20: "gesture",
    22: "mesh",
    25: "settings",
    26: "material",
}

MAX_INV_RESPONSE_BYTES = 4 * 1024 * 1024


def _norm_uuid(val: Any) -> str:
    if isinstance(val, uuid.UUID):
        return str(val)
    s = str(val or "").strip()
    if not s:
        return ""
    try:
        return str(uuid.UUID(s))
    except ValueError:
        return s


def _folder_type_name(code: Any) -> tuple[int, str]:
    try:
        c = int(code)
    except (TypeError, ValueError):
        c = -1
    return c, SL_FOLDER_TYPES.get(c, "folder")


def _inv_type_name(code: Any) -> str:
    if isinstance(code, str) and code.strip() and not code.strip().lstrip("-").isdigit():
        return code.strip().lower()
    try:
        return SL_INVENTORY_TYPES.get(int(code), "item")
    except (TypeError, ValueError):
        return "item"


def build_inventory_tree(
    inventory_root: list[Any] | None,
    inventory_skeleton: list[Any] | None,
) -> dict[str, Any]:
    """Convert login.cgi `inventory-root` + `inventory-skeleton` into a safe tree."""
    root_id = ""
    if isinstance(inventory_root, list) and inventory_root:
        first = inventory_root[0]
        if isinstance(first, dict):
            root_id = _norm_uuid(first.get("folder_id"))

    nodes: dict[str, dict[str, Any]] = {}
    if isinstance(inventory_skeleton, list):
        for raw in inventory_skeleton:
            if not isinstance(raw, dict):
                continue
            fid = _norm_uuid(raw.get("folder_id"))
            if not fid:
                continue
            pid = _norm_uuid(raw.get("parent_id"))
            t_code, t_name = _folder_type_name(raw.get("type_default", -1))
            try:
                version = int(raw.get("version") or 0)
            except (TypeError, ValueError):
                version = 0
            nodes[fid] = {
                "id": fid,
                "parentId": pid,
                "name": str(raw.get("name") or "Folder")[:120],
                "folderType": t_name,
                "folderTypeCode": t_code,
                "version": version,
                "children": [],
            }

    if not root_id:
        for fid, node in nodes.items():
            if node["folderTypeCode"] == 8 or not node["parentId"] or node["parentId"] == str(uuid.UUID(int=0)):
                root_id = fid
                break

    if root_id and root_id not in nodes:
        nodes[root_id] = {
            "id": root_id,
            "parentId": "",
            "name": "My Inventory",
            "folderType": "root_inventory",
            "folderTypeCode": 8,
            "version": 0,
            "children": [],
        }

    children_map: dict[str, list[dict[str, Any]]] = {}
    for fid, node in nodes.items():
        if fid == root_id:
            continue
        pid = node["parentId"] if node["parentId"] in nodes else root_id
        children_map.setdefault(pid, []).append(node)

    for lst in children_map.values():
        lst.sort(key=lambda n: (n["folderTypeCode"] == 14, n["name"].casefold()))

    def attach(fid: str, depth: int = 0) -> dict[str, Any]:
        node = dict(nodes[fid])
        if depth < 16:
            node["children"] = [attach(c["id"], depth + 1) for c in children_map.get(fid, [])]
        else:
            node["children"] = []
        return node

    root_tree = attach(root_id) if root_id and root_id in nodes else None
    flat_folders = [
        {
            "id": n["id"],
            "parentId": n["parentId"],
            "name": n["name"],
            "folderType": n["folderType"],
            "folderTypeCode": n["folderTypeCode"],
            "version": n["version"],
        }
        for n in sorted(nodes.values(), key=lambda x: x["name"].casefold())
    ]
    return {
        "rootId": root_id,
        "folderCount": len(nodes),
        "root": root_tree,
        "folders": flat_folders,
    }


def _default_inv_post(url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" and not (parsed.scheme == "http" and (parsed.hostname or "") in ("127.0.0.1", "localhost", "::1")):
        raise ValueError("refusing insecure FetchInventoryDescendents2 URL")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/llsd+xml",
            "Accept": "application/llsd+xml",
            "User-Agent": "InRealm WebViewer/0.1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(MAX_INV_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


class SlInventoryFetcher:
    """On-demand FetchInventoryDescendents2 CAPS client with TTL cache."""

    def __init__(
        self,
        cap_url: str,
        owner_id: str,
        *,
        http_post: Callable[[str, bytes, float], tuple[int, bytes]] | None = None,
        cache_ttl: float = 60.0,
        timeout: float = 15.0,
    ) -> None:
        self._cap_url = str(cap_url or "")
        self._owner_id = _norm_uuid(owner_id)
        self._http_post = http_post or _default_inv_post
        self._cache_ttl = float(cache_ttl)
        self._timeout = float(timeout)
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    @property
    def available(self) -> bool:
        return bool(self._cap_url and self._owner_id)

    def fetch_folder(self, folder_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
        fid = _norm_uuid(folder_id)
        try:
            fid_uuid = uuid.UUID(fid)
            owner_uuid = uuid.UUID(self._owner_id)
        except ValueError:
            raise ValueError("invalid_folder_or_owner_uuid") from None

        now = time.monotonic()
        with self._lock:
            if not force_refresh and fid in self._cache:
                ts, cached = self._cache[fid]
                if now - ts < self._cache_ttl:
                    return dict(cached)

        if not self._cap_url:
            raise RuntimeError("fetch_inventory_cap_unavailable")

        req_llsd = {
            "folders": [
                {
                    "folder_id": fid_uuid,
                    "owner_id": owner_uuid,
                    "fetch_folders": True,
                    "fetch_items": True,
                    "sort_order": 0,
                }
            ]
        }
        status, raw = self._http_post(self._cap_url, llsd.dumps(req_llsd), self._timeout)
        if status != 200 or not raw:
            raise RuntimeError(f"inventory_caps_http_{status}")
        if len(raw) > MAX_INV_RESPONSE_BYTES:
            raise RuntimeError("inventory_caps_too_large")

        parsed = llsd.loads(raw)
        if not isinstance(parsed, dict):
            raise RuntimeError("inventory_caps_invalid_llsd")

        folders_arr = parsed.get("folders")
        entry = folders_arr[0] if isinstance(folders_arr, list) and folders_arr and isinstance(folders_arr[0], dict) else {}

        subfolders: list[dict[str, Any]] = []
        raw_cats = entry.get("categories")
        if isinstance(raw_cats, list):
            for c in raw_cats:
                if not isinstance(c, dict):
                    continue
                cid = _norm_uuid(c.get("category_id") or c.get("folder_id"))
                if not cid:
                    continue
                t_code, t_name = _folder_type_name(c.get("type", c.get("type_default", -1)))
                subfolders.append({
                    "id": cid,
                    "parentId": _norm_uuid(c.get("parent_id")) or fid,
                    "name": str(c.get("name") or "Folder")[:120],
                    "folderType": t_name,
                    "folderTypeCode": t_code,
                    "version": int(c.get("version") or 0),
                })

        items: list[dict[str, Any]] = []
        raw_items = entry.get("items")
        if isinstance(raw_items, list):
            for it in raw_items:
                if not isinstance(it, dict):
                    continue
                iid = _norm_uuid(it.get("item_id") or it.get("id"))
                if not iid:
                    continue
                items.append({
                    "id": iid,
                    "parentId": _norm_uuid(it.get("parent_id")) or fid,
                    "name": str(it.get("name") or "Unnamed")[:120],
                    "description": str(it.get("desc") or "")[:200],
                    "type": _inv_type_name(it.get("type", -1)),
                    "inventoryType": _inv_type_name(it.get("inv_type", it.get("type", -1))),
                    "assetId": _norm_uuid(it.get("asset_id")),
                    "createdAt": int(it.get("created_at") or 0),
                    "flags": int(it.get("flags") or 0),
                })

        subfolders.sort(key=lambda x: x["name"].casefold())
        items.sort(key=lambda x: x["name"].casefold())
        result = {
            "folderId": fid,
            "version": int(entry.get("version") or 0),
            "descendents": int(entry.get("descendents") or (len(subfolders) + len(items))),
            "folders": subfolders,
            "items": items,
            "source": "sl_caps",
        }
        with self._lock:
            self._cache[fid] = (now, result)
        return dict(result)
