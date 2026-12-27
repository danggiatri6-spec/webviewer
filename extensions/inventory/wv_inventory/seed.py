"""Default SL-style inventory library used to seed a fresh inventory database.

The layout follows the viewer's default inventory hierarchy (LLFolderType):
My Inventory -> Clothes / Body Parts / Objects / Landmarks / Notecards /
Scripts / Animations / Gestures / Sounds / Textures / Mesh / Outfits(Current
Outfit) / Trash / Received Items (inbox, FT_INBOX=50). Items carry SL-shaped
fields: asset id + type, inventory type, flags, five-mask permissions and sale
info; the two inbox items are the Direct Delivery result of the seeded
marketplace orders.
"""
from __future__ import annotations

from typing import Dict, List, Tuple

from .model import (
    PERM_ALL,
    PERM_COPY,
    PERM_MODIFY,
    PERM_TRANSFER,
    Category,
    II_FLAGS_LANDMARK_VISITED,
    Item,
    Permissions,
)

OWNER = "a11ce000-0000-4000-8000-000000000001"
GROUP = "6a000000-0000-4000-8000-000000000001"

ROOT_ID = "f0000000-0000-4000-8000-000000000000"
F_CLOTHES = "f0000000-0000-4000-8000-000000000001"
F_BODYPART = "f0000000-0000-4000-8000-000000000002"
F_OBJECTS = "f0000000-0000-4000-8000-000000000003"
F_LANDMARKS = "f0000000-0000-4000-8000-000000000004"
F_NOTECARDS = "f0000000-0000-4000-8000-000000000005"
F_SCRIPTS = "f0000000-0000-4000-8000-000000000006"
F_ANIMATIONS = "f0000000-0000-4000-8000-000000000007"
F_GESTURES = "f0000000-0000-4000-8000-000000000008"
F_SOUNDS = "f0000000-0000-4000-8000-000000000009"
F_TEXTURES = "f0000000-0000-4000-8000-00000000000a"
F_MESH = "f0000000-0000-4000-8000-00000000000b"
F_OUTFITS = "f0000000-0000-4000-8000-00000000000c"
F_CURRENT_OUTFIT = "f0000000-0000-4000-8000-00000000000d"
F_TRASH = "f0000000-0000-4000-8000-00000000000e"
# SL standard inbox folder (LLFolderType::FT_INBOX = 50): every avatar has
# "Received Items"; Direct Delivery / marketplace purchases land here.
F_INBOX = "f0000000-0000-4000-8000-00000000000f"
INBOX_NAME = "Received Items"
# two seed items in the inbox match the delivered marketplace seed orders (47/48)
SEED_RECEIVED_ITEM_IDS = (
    "a0000000-0000-4000-8000-000000000047",
    "a0000000-0000-4000-8000-000000000048",
)

BASE_TIME = 1766900000


def _item_id(n: int) -> str:
    return f"a0000000-0000-4000-8000-{n:012d}"


def _asset_id(n: int) -> str:
    return f"b1000000-0000-4000-8000-{n:012d}"


def _perm(**overrides) -> Permissions:
    base = dict(creator=OWNER, owner=OWNER, everyone_mask=PERM_ALL, next_owner_mask=PERM_ALL)
    base.update(overrides)
    return Permissions(**base)


def _cat(cid: str, parent: str, name: str, folder_type: str, desc: str = "", version: int = 1, created: int = BASE_TIME) -> Category:
    return Category(
        id=cid, parent_id=parent, name=name, folder_type=folder_type,
        preferred_type="", description=desc, version=version,
        permissions=_perm(), created_at=created,
    )


def _item(n: int, parent: str, name: str, asset_type: str, inv_type: str, desc: str = "",
          flags: int = 0, sale: Tuple[str, int] = ("not", 0), perm: Permissions | None = None,
          created: int | None = None) -> Item:
    return Item(
        id=_item_id(n), parent_id=parent, name=name, asset_id=_asset_id(n),
        asset_type=asset_type, inventory_type=inv_type, description=desc,
        flags=flags, sale_type=sale[0], sale_price=sale[1],
        permissions=perm or _perm(),
        created_at=created if created is not None else BASE_TIME + n * 3600,
    )


def default_categories() -> List[Category]:
    return [
        _cat(ROOT_ID, "", "My Inventory", "root_inventory", "个人库存根目录"),
        _cat(F_CLOTHES, ROOT_ID, "Clothes", "clothing", "可穿着的服装与配饰"),
        _cat(F_BODYPART, ROOT_ID, "Body Parts", "bodypart", "皮肤、发型、眼睛等身体部件"),
        _cat(F_OBJECTS, ROOT_ID, "Objects", "object", "可放置的物件与家具"),
        _cat(F_LANDMARKS, ROOT_ID, "Landmarks", "landmark", "保存的地点书签"),
        _cat(F_NOTECARDS, ROOT_ID, "Notecards", "notecard", "记事本与说明"),
        _cat(F_SCRIPTS, ROOT_ID, "Scripts", "lsl_text", "LSL 脚本源码"),
        _cat(F_ANIMATIONS, ROOT_ID, "Animations", "animation", "动作动画"),
        _cat(F_GESTURES, ROOT_ID, "Gestures", "gesture", "手势与快捷动作"),
        _cat(F_SOUNDS, ROOT_ID, "Sounds", "sound", "音效与环境声"),
        _cat(F_TEXTURES, ROOT_ID, "Textures", "texture", "纹理贴图"),
        _cat(F_MESH, ROOT_ID, "Mesh", "mesh", "网格模型"),
        _cat(F_OUTFITS, ROOT_ID, "Outfits", "my_outfits", "保存的套装"),
        _cat(F_CURRENT_OUTFIT, F_OUTFITS, "Current Outfit", "current_outfit", "当前穿着的套装"),
        _cat(F_TRASH, ROOT_ID, "Trash", "trash", "回收站（30 天后清空）"),
        _cat(F_INBOX, ROOT_ID, INBOX_NAME, "inbox", "Direct Delivery / 商城购买到货目录"),
    ]


def default_items() -> List[Item]:
    no_modify = _perm(everyone_mask=PERM_ALL & ~PERM_MODIFY)
    no_transfer_after = _perm(next_owner_mask=PERM_COPY | PERM_MODIFY)
    resale_copy = _perm(everyone_mask=PERM_COPY | PERM_TRANSFER, next_owner_mask=PERM_COPY | PERM_TRANSFER)
    group_shared = _perm(group=GROUP, group_mask=PERM_COPY | PERM_MODIFY)
    return [
        # Clothes (wearable, asset type "clothing")
        _item(1, F_CLOTHES, "亚麻衬衫（米色）", "clothing", "wearable", "透气亚麻材质，默认配色。"),
        _item(2, F_CLOTHES, "帆布鞋（白色）", "clothing", "wearable", "低帮帆布鞋，适合海边散步。"),
        _item(3, F_CLOTHES, "直筒牛仔裤", "clothing", "wearable", "经典水洗蓝。"),
        _item(4, F_CLOTHES, "灯芯绒外套", "clothing", "wearable", "秋冬限定色，仅原版出售。", sale=("original", 120), perm=no_transfer_after),
        # Body Parts
        _item(5, F_BODYPART, "基础皮肤（暖调）", "bodypart", "wearable", "暖调基础皮肤。", flags=1),
        _item(6, F_BODYPART, "榛色眼睛", "bodypart", "wearable", "榛色虹膜。", flags=2),
        _item(7, F_BODYPART, "短发造型", "bodypart", "wearable", "清爽短发。", flags=3),
        # Objects
        _item(8, F_OBJECTS, "折叠露营椅", "object", "object", "可收起的轻便露营椅。", flags=0x200000, perm=group_shared),
        _item(9, F_OBJECTS, "炭火小烤炉", "object", "object", "带炭火粒子特效的小烤炉。"),
        _item(10, F_OBJECTS, "观海长椅（可坐）", "object", "object", "脚本支持坐下（bench_seat）。", flags=0x200000, perm=no_modify),
        # Landmarks
        _item(11, F_LANDMARKS, "灯塔集合点", "landmark", "landmark", "Coastal Demo · 灯塔脚下集合点。", flags=II_FLAGS_LANDMARK_VISITED),
        _item(12, F_LANDMARKS, "码头签到点", "landmark", "landmark", "Coastal Demo · 木栈桥码头。"),
        # Notecards
        _item(13, F_NOTECARDS, "海边场景搭建笔记", "notecard", "notecard", "地形、水面与模型摆放记录。"),
        _item(14, F_NOTECARDS, "InRealm 轻量模式说明", "notecard", "notecard", "Player Mode 五大功能与扩展说明。"),
        # Scripts
        _item(15, F_SCRIPTS, "灯塔归位.lsl", "lsl_text", "lsl", "把灯塔复位到场景默认坐标。"),
        _item(16, F_SCRIPTS, "长椅坐姿.lsl", "lsl_text", "lsl", "坐下动画与视角切换。"),
        # Animations
        _item(17, F_ANIMATIONS, "坐下·放松", "animation", "animation", "坐在长椅上的放松待机动作。"),
        _item(18, F_ANIMATIONS, "挥手打招呼", "animation", "animation", "面向他人挥手。"),
        # Gestures
        _item(19, F_GESTURES, "挥手致意", "gesture", "gesture", "触发「挥手打招呼」动画并说你好。"),
        # Sounds
        _item(20, F_SOUNDS, "海浪环境音", "sound", "sound", "循环海浪声。"),
        # Textures
        _item(21, F_TEXTURES, "水波法线贴图", "texture", "texture", "512×512 水面法线。", perm=resale_copy),
        # Mesh
        _item(22, F_MESH, "灯塔模型（LOD2）", "mesh", "mesh", "灯塔的 LOD2 网格，可复制出售。", sale=("copy", 240), perm=resale_copy),
        # Received Items (inbox): landed by Direct Delivery for the seeded marketplace orders
        _item(47, F_INBOX, "Matte Lipstick Set", "clothing", "wearable",
              "Direct Delivery · 订单 0d000000-0000-4000-8000-000000000001", created=BASE_TIME + 1012),
        _item(48, F_INBOX, "Avatar Shape Pack", "bodypart", "wearable",
              "Direct Delivery · 订单 0d000000-0000-4000-8000-000000000002", created=BASE_TIME + 2010),
    ]


def default_worn() -> Dict[str, str]:
    """item id -> wearable slot for the current outfit (5 worn items)."""
    return {
        _item_id(1): "shirt",
        _item_id(2): "shoes",
        _item_id(3): "pants",
        _item_id(5): "skin",
        _item_id(7): "hair",
    }


def default_library() -> Tuple[List[Category], List[Item], Dict[str, str]]:
    return default_categories(), default_items(), default_worn()