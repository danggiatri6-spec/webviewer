"""SL inventory domain model (value objects + validation rules).

Mirrors the subset of the Second Life viewer inventory model that a Player-mode
web viewer needs to browse an inventory: folders (LLInventoryCategory), items
(LLInventoryItem), permission bit masks (LLPermissions) and sale info
(LLSaleInfo). Numeric codes match the viewer enums so SL payloads can be
mapped 1:1 when a real session is wired in.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

# ---- permission bits (indra/llinventory/llpermissionsflags.h) -------------
PERM_TRANSFER = 1 << 13  # 0x00002000
PERM_MODIFY = 1 << 14    # 0x00004000
PERM_COPY = 1 << 15      # 0x00008000
PERM_MOVE = 1 << 19      # 0x00080000
PERM_ALL = 0x7FFFFFFF

_PERM_BITS = (
    ("copy", PERM_COPY),
    ("modify", PERM_MODIFY),
    ("transfer", PERM_TRANSFER),
    ("move", PERM_MOVE),
)

# ---- LLAssetType::EType (indra/llcommon/llassettype.h) --------------------
ASSET_TYPES: Dict[str, int] = {
    "texture": 0,
    "sound": 1,
    "callingcard": 2,
    "landmark": 3,
    "script": 4,
    "clothing": 5,
    "object": 6,
    "notecard": 7,
    "category": 8,
    "lsl_text": 10,
    "bodypart": 13,
    "animation": 20,
    "gesture": 21,
    "link": 24,
    "mesh": 49,
    "settings": 56,
    "material": 57,
    "gltf": 58,
    "gltf_bin": 59,
    "unknown": 255,
}

# ---- LLInventoryType::EType (indra/llinventory/llinventorytype.h) ----------
INVENTORY_TYPES: Dict[str, int] = {
    "texture": 0,
    "sound": 1,
    "callingcard": 2,
    "landmark": 3,
    "object": 6,
    "notecard": 7,
    "category": 8,
    "root_category": 9,
    "lsl": 10,
    "snapshot": 15,
    "attachment": 17,
    "wearable": 18,
    "animation": 19,
    "gesture": 20,
    "mesh": 22,
    "widget": 23,
    "person": 24,
    "settings": 25,
    "material": 26,
    "gltf": 27,
    "gltf_bin": 28,
    "unknown": 255,
}

# ---- LLFolderType::EType (indra/llinventory/llfoldertype.h) ---------------
# name -> (numeric code, 中文标签, preferred LLInventoryType name or "")
FOLDER_TYPES: Dict[str, tuple] = {
    "texture": (0, "纹理", "texture"),
    "sound": (1, "声音", "sound"),
    "callingcard": (2, "名片", "callingcard"),
    "landmark": (3, "地标", "landmark"),
    "clothing": (5, "服装", "wearable"),
    "object": (6, "物件", "object"),
    "notecard": (7, "记事本", "notecard"),
    "root_inventory": (8, "我的库存", ""),
    "lsl_text": (10, "脚本", "lsl"),
    "bodypart": (13, "身体部件", "wearable"),
    "trash": (14, "回收站", ""),
    "snapshot_category": (15, "快照", "snapshot"),
    "lost_and_found": (16, "失物招领", ""),
    "animation": (20, "动画", "animation"),
    "gesture": (21, "手势", "gesture"),
    "favorite": (23, "收藏夹", ""),
    "current_outfit": (46, "当前套装", ""),
    "outfit": (47, "套装", ""),
    "my_outfits": (48, "我的套装", ""),
    "mesh": (49, "网格", "mesh"),
    "inbox": (50, "收到物品（Received Items）", ""),
    "outbox": (51, "发件箱", ""),
    "basic_root": (52, "基础根目录", ""),
    "marketplace_listings": (53, "市场挂牌", "object"),
    "marketplace_stock": (54, "市场库存", "object"),
}

# LLSaleInfo::EForSale
SALE_TYPES = {"not": 0, "original": 1, "copy": 2}

# LLWearableType slots we model for the "worn" view (current outfit).
WEARABLE_SLOTS = (
    "shape", "skin", "eyes", "hair", "shirt", "pants", "shoes", "socks",
    "jacket", "gloves", "undershirt", "skirt", "alpha",
)

# LLInventoryItemFlags::EType
II_FLAGS_NONE = 0
II_FLAGS_LANDMARK_VISITED = 1
II_FLAGS_OBJECT_HAS_MULTIPLE_ITEMS = 0x200000
II_FLAGS_SUBTYPE_MASK = 0xFF

NAME_MAX = 63   # SL item/category names are limited to 63 bytes
DESC_MAX = 127  # descriptions to 127 bytes

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class ValidationError(ValueError):
    """Raised when an inventory object violates the SL model constraints."""


def is_uuid(value: str) -> bool:
    return isinstance(value, str) and bool(_UUID_RE.match(value))


def mask_to_names(mask: int) -> List[str]:
    return [name for name, bit in _PERM_BITS if mask & bit]


def _check_text(value: str, field_name: str, max_len: int, allow_empty: bool) -> None:
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must be a string")
    if not allow_empty and not value.strip():
        raise ValidationError(f"{field_name} must not be empty")
    if len(value.encode("utf-8")) > max_len:
        raise ValidationError(f"{field_name} exceeds {max_len} bytes")


@dataclass(frozen=True)
class Permissions:
    """LLPermissions: creator/owner/group ids + five permission masks."""

    creator: str
    owner: str
    last_owner: str = ""
    group: str = ""
    base: int = PERM_ALL
    owner_mask: int = PERM_ALL
    group_mask: int = 0
    everyone_mask: int = PERM_ALL
    next_owner_mask: int = PERM_ALL
    is_group_owned: bool = False

    def validate(self) -> None:
        for name in ("creator", "owner", "last_owner", "group"):
            value = getattr(self, name)
            if value and not is_uuid(value):
                raise ValidationError(f"permissions.{name} must be a UUID")
        for name in ("base", "owner_mask", "group_mask", "everyone_mask", "next_owner_mask"):
            value = getattr(self, name)
            if not isinstance(value, int) or value < 0 or value > PERM_ALL:
                raise ValidationError(f"permissions.{name} out of range")

    # Effective rights follow LLPermissions::fix() (llpermissions.cpp):
    #   owner      = base & owner
    #   group      = base & group & owner
    #   everyone   = base & everyone & owner, and modify is never granted to everyone
    #   next owner = base & next owner (next owner uses base, since you may sell locked objects)
    def effective_owner(self) -> int:
        return self.base & self.owner_mask

    def effective_group(self) -> int:
        return self.base & self.group_mask & self.owner_mask

    def effective_everyone(self) -> int:
        return self.base & self.everyone_mask & self.owner_mask & ~PERM_MODIFY

    def effective_next_owner(self) -> int:
        return self.base & self.next_owner_mask

    def to_dict(self) -> dict:
        return {
            "creator": self.creator,
            "owner": self.owner,
            "lastOwner": self.last_owner,
            "group": self.group,
            "isGroupOwned": self.is_group_owned,
            "masks": {
                "base": self.base,
                "owner": self.owner_mask,
                "group": self.group_mask,
                "everyone": self.everyone_mask,
                "nextOwner": self.next_owner_mask,
            },
            "ownerRights": mask_to_names(self.effective_owner()),
            "groupRights": mask_to_names(self.effective_group()),
            "everyoneRights": mask_to_names(self.effective_everyone()),
            "nextOwnerRights": mask_to_names(self.effective_next_owner()),
        }

    @staticmethod
    def from_dict(doc: dict) -> "Permissions":
        masks = doc.get("masks", {})
        return Permissions(
            creator=doc.get("creator", ""),
            owner=doc.get("owner", ""),
            last_owner=doc.get("lastOwner", ""),
            group=doc.get("group", ""),
            base=int(masks.get("base", PERM_ALL)),
            owner_mask=int(masks.get("owner", PERM_ALL)),
            group_mask=int(masks.get("group", 0)),
            everyone_mask=int(masks.get("everyone", PERM_ALL)),
            next_owner_mask=int(masks.get("nextOwner", PERM_ALL)),
            is_group_owned=bool(doc.get("isGroupOwned", False)),
        )


def _validate_sale(sale_type: str, sale_price: int) -> None:
    if sale_type not in SALE_TYPES:
        raise ValidationError(f"saleType must be one of {sorted(SALE_TYPES)}")
    if not isinstance(sale_price, int) or sale_price < 0 or sale_price > 999999:
        raise ValidationError("salePrice out of range")


@dataclass
class Category:
    """LLInventoryCategory: a folder in the inventory tree."""

    id: str
    parent_id: str
    name: str
    folder_type: str = "basic_root"
    preferred_type: str = ""
    description: str = ""
    version: int = 1
    permissions: Optional[Permissions] = None
    created_at: int = 0

    def validate(self) -> None:
        if not is_uuid(self.id):
            raise ValidationError("category.id must be a UUID")
        if self.parent_id and not is_uuid(self.parent_id):
            raise ValidationError("category.parentId must be a UUID or empty")
        _check_text(self.name, "category.name", NAME_MAX, allow_empty=False)
        _check_text(self.description, "category.description", DESC_MAX, allow_empty=True)
        if self.folder_type not in FOLDER_TYPES:
            raise ValidationError(f"unknown folderType: {self.folder_type}")
        if self.preferred_type and self.preferred_type not in INVENTORY_TYPES:
            raise ValidationError(f"unknown preferredType: {self.preferred_type}")
        if not isinstance(self.version, int) or self.version < 1:
            raise ValidationError("category.version must be >= 1")
        if self.permissions is not None:
            self.permissions.validate()

    @property
    def folder_type_code(self) -> int:
        return FOLDER_TYPES[self.folder_type][0]

    @property
    def folder_type_label(self) -> str:
        return FOLDER_TYPES[self.folder_type][1]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "parentId": self.parent_id,
            "type": "category",
            "name": self.name,
            "description": self.description,
            "folderType": self.folder_type,
            "folderTypeCode": self.folder_type_code,
            "folderTypeLabel": self.folder_type_label,
            "preferredType": self.preferred_type,
            "version": self.version,
            "createdAt": self.created_at,
            "permissions": self.permissions.to_dict() if self.permissions else None,
        }


@dataclass
class Item:
    """LLInventoryItem: an item that lives inside a category."""

    id: str
    parent_id: str
    name: str
    asset_id: str
    asset_type: str
    inventory_type: str
    description: str = ""
    flags: int = 0
    sale_type: str = "not"
    sale_price: int = 0
    permissions: Optional[Permissions] = None
    created_at: int = 0

    def validate(self) -> None:
        if not is_uuid(self.id):
            raise ValidationError("item.id must be a UUID")
        if not is_uuid(self.parent_id):
            raise ValidationError("item.parentId must be a UUID")
        if not is_uuid(self.asset_id):
            raise ValidationError("item.assetId must be a UUID")
        _check_text(self.name, "item.name", NAME_MAX, allow_empty=False)
        _check_text(self.description, "item.description", DESC_MAX, allow_empty=True)
        if self.asset_type not in ASSET_TYPES:
            raise ValidationError(f"unknown assetType: {self.asset_type}")
        if self.inventory_type not in INVENTORY_TYPES:
            raise ValidationError(f"unknown inventoryType: {self.inventory_type}")
        if not isinstance(self.flags, int) or self.flags < 0:
            raise ValidationError("item.flags must be a non-negative integer")
        _validate_sale(self.sale_type, self.sale_price)
        if self.permissions is not None:
            self.permissions.validate()

    @property
    def asset_type_code(self) -> int:
        return ASSET_TYPES[self.asset_type]

    @property
    def inventory_type_code(self) -> int:
        return INVENTORY_TYPES[self.inventory_type]

    @property
    def subtype(self) -> int:
        return self.flags & II_FLAGS_SUBTYPE_MASK

    @property
    def for_sale(self) -> bool:
        return self.sale_type != "not"

    def to_dict(self, full: bool = False) -> dict:
        out = {
            "id": self.id,
            "parentId": self.parent_id,
            "type": "item",
            "name": self.name,
            "description": self.description,
            "assetId": self.asset_id,
            "assetType": self.asset_type,
            "assetTypeCode": self.asset_type_code,
            "inventoryType": self.inventory_type,
            "inventoryTypeCode": self.inventory_type_code,
            "flags": self.flags,
            "subtype": self.subtype,
            "saleType": self.sale_type,
            "price": self.sale_price,
            "currency": "L$",
            "forSale": self.for_sale,
            "createdAt": self.created_at,
        }
        if self.permissions:
            if full:
                out["permissions"] = self.permissions.to_dict()
            else:
                out["canCopy"] = bool(self.permissions.effective_owner() & PERM_COPY)
                out["canModify"] = bool(self.permissions.effective_owner() & PERM_MODIFY)
                out["canTransfer"] = bool(self.permissions.effective_owner() & PERM_TRANSFER)
        if full:
            out["permissions"] = self.permissions.to_dict() if self.permissions else None
        return out