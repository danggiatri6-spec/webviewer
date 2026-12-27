"""Unit tests for the inventory extension (wv_inventory).

Run:  python3 -m unittest discover -s extensions -p "test_*.py" -v
or:   python3 extensions/inventory/tests/test_inventory.py
"""
import os
import shutil
import sys
import tempfile
import unittest
from urllib.parse import parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE_DIR = os.path.dirname(HERE)
SDK_DIR = os.path.join(os.path.dirname(MODULE_DIR), "_sdk")
for p in (MODULE_DIR, SDK_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from wv_ext import Request  # noqa: E402

from wv_inventory import model  # noqa: E402
from wv_inventory.api import build_app  # noqa: E402
from wv_inventory.model import (  # noqa: E402
    PERM_ALL, PERM_COPY, PERM_MODIFY, PERM_TRANSFER, Category, Item, Permissions, ValidationError,
    mask_to_names,
)
from wv_inventory.seed import (  # noqa: E402
    F_CLOTHES, F_CURRENT_OUTFIT, F_OBJECTS, F_OUTFITS, F_SCRIPTS, OWNER, ROOT_ID,
)
from wv_inventory.service import InventoryService  # noqa: E402

EXPECTED_SUMMARY = "15 个文件夹 · 22 件物品 · 5 件穿着中"


def call(app, method, path, query=None):
    qs = parse_qs(query or "", keep_blank_values=True)
    return app.dispatch(Request(method, path, qs, {}, b""))


class ModelTests(unittest.TestCase):
    def test_permissions_effective_rights(self):
        perms = Permissions(
            creator=OWNER, owner=OWNER,
            base=PERM_ALL, owner_mask=PERM_ALL, everyone_mask=PERM_ALL,
            next_owner_mask=PERM_COPY | PERM_MODIFY,
        )
        self.assertEqual(perms.effective_owner() & PERM_MODIFY, PERM_MODIFY)
        # everyone never gets modify, even when the raw mask allows it (LLPermissions::fix)
        self.assertEqual(perms.effective_everyone() & PERM_MODIFY, 0)
        self.assertEqual(perms.effective_everyone() & PERM_COPY, PERM_COPY)
        self.assertFalse(perms.effective_next_owner() & PERM_TRANSFER)
        doc = perms.to_dict()
        self.assertIn("modify", doc["ownerRights"])
        self.assertNotIn("modify", doc["everyoneRights"])
        self.assertEqual(set(doc["nextOwnerRights"]), {"copy", "modify"})
        # owner mask caps everyone and group
        capped = Permissions(creator=OWNER, owner=OWNER, owner_mask=PERM_ALL & ~PERM_TRANSFER,
                             everyone_mask=PERM_ALL, next_owner_mask=PERM_ALL)
        self.assertNotIn("transfer", mask_to_names(capped.effective_everyone()))
        self.assertIn("transfer", mask_to_names(capped.effective_next_owner()))

    def test_permissions_roundtrip(self):
        perms = Permissions(creator=OWNER, owner=OWNER, group="6a000000-0000-4000-8000-000000000001",
                            group_mask=PERM_COPY, everyone_mask=0, next_owner_mask=PERM_COPY)
        again = Permissions.from_dict(perms.to_dict())
        self.assertEqual(perms, again)

    def test_permissions_validation(self):
        with self.assertRaises(ValidationError):
            Permissions(creator="not-a-uuid", owner=OWNER).validate()
        with self.assertRaises(ValidationError):
            Permissions(creator=OWNER, owner=OWNER, base=-1).validate()

    def test_category_validation(self):
        ok = Category(id=ROOT_ID, parent_id="", name="My Inventory", folder_type="root_inventory")
        ok.validate()
        with self.assertRaises(ValidationError):
            Category(id="bad", parent_id="", name="x", folder_type="root_inventory").validate()
        with self.assertRaises(ValidationError):
            Category(id=ROOT_ID, parent_id="", name="x" * 64, folder_type="root_inventory").validate()
        with self.assertRaises(ValidationError):
            Category(id=ROOT_ID, parent_id="", name="x", folder_type="nope").validate()

    def test_item_validation_and_codes(self):
        item = Item(id="a0000000-0000-4000-8000-000000000001", parent_id=F_OBJECTS, name="灯塔网格",
                    asset_id="b1000000-0000-4000-8000-000000000022", asset_type="mesh",
                    inventory_type="mesh", flags=0x200000 | 5, sale_type="copy", sale_price=240)
        item.validate()
        self.assertEqual(item.asset_type_code, 49)
        self.assertEqual(item.inventory_type_code, 22)
        self.assertEqual(item.subtype, 5)
        item.flags = 0x200000
        self.assertEqual(item.subtype, 0)
        self.assertTrue(item.for_sale)
        with self.assertRaises(ValidationError):
            Item(id=item.id, parent_id=item.parent_id, name="", asset_id=item.asset_id,
                 asset_type="mesh", inventory_type="mesh").validate()
        with self.assertRaises(ValidationError):
            Item(id=item.id, parent_id=item.parent_id, name="n", asset_id=item.asset_id,
                 asset_type="mesh", inventory_type="mesh", sale_type="bogus").validate()
        with self.assertRaises(ValidationError):
            Item(id=item.id, parent_id=item.parent_id, name="n", asset_id=item.asset_id,
                 asset_type="mesh", inventory_type="mesh", sale_price=-1).validate()

    def test_enum_tables_match_sl_headers(self):
        self.assertEqual(model.ASSET_TYPES["mesh"], 49)
        self.assertEqual(model.ASSET_TYPES["settings"], 56)
        self.assertEqual(model.ASSET_TYPES["material"], 57)
        self.assertEqual(model.ASSET_TYPES["gltf"], 58)
        self.assertEqual(model.ASSET_TYPES["gltf_bin"], 59)
        self.assertEqual(model.INVENTORY_TYPES["gltf_bin"], 28)
        self.assertEqual(model.INVENTORY_TYPES["mesh"], 22)
        self.assertEqual(model.FOLDER_TYPES["current_outfit"][0], 46)
        self.assertEqual(model.FOLDER_TYPES["marketplace_stock"][0], 54)
        self.assertEqual(model.SALE_TYPES, {"not": 0, "original": 1, "copy": 2})


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wv-inventory-test-")
        self.service = InventoryService(self.tmp)
        self.app = build_app(self.service, "0.2.0")

    def tearDown(self):
        self.service.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def get(self, path, query=None):
        resp = call(self.app, "GET", path, query)
        return resp.status, resp.payload

    # -- seeding / persistence --------------------------------------------
    def test_fresh_dir_is_seeded_once(self):
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "inventory.sqlite3")))
        self.assertEqual(self.service.summary_text(), EXPECTED_SUMMARY)
        again = InventoryService(self.tmp)
        try:
            self.assertEqual(again.summary_text(), EXPECTED_SUMMARY)
            self.assertEqual(again.stats()["items"], 22)
            self.assertEqual(len(again.worn()["items"]), 5)
        finally:
            again.close()

    def test_summary_endpoint(self):
        status, body = self.get("/summary")
        self.assertEqual(status, 200)
        self.assertEqual(body["rootId"], ROOT_ID)
        self.assertEqual((body["folders"], body["items"], body["worn"]), (15, 22, 5))
        self.assertEqual(body["text"], EXPECTED_SUMMARY)
        self.assertEqual(body["forSale"], 2)

    def test_health_endpoint(self):
        status, body = self.get("/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["id"], "inventory")
        self.assertEqual(body["version"], "0.2.0")
        self.assertEqual(body["summary"], EXPECTED_SUMMARY)

    # -- tree / folders ----------------------------------------------------
    def test_tree_shape(self):
        status, body = self.get("/tree")
        self.assertEqual(status, 200)
        self.assertEqual(body["folders"], 15)
        self.assertEqual(body["items"], 22)
        root = body["root"]
        self.assertEqual(root["id"], ROOT_ID)
        self.assertEqual(root["folderType"], "root_inventory")
        names = [c["name"] for c in root["children"]]
        self.assertEqual(len(names), 13)
        self.assertIn("Objects", names)
        objects = next(c for c in root["children"] if c["name"] == "Objects")
        self.assertEqual(objects["count"], 3)
        outfits = next(c for c in root["children"] if c["name"] == "Outfits")
        self.assertEqual([c["name"] for c in outfits["children"]], ["Current Outfit"])
        self.assertEqual(outfits["children"][0]["id"], F_CURRENT_OUTFIT)
        self.assertEqual(outfits["children"][0]["folderType"], "current_outfit")

    def test_folder_by_name_and_id(self):
        status, body = self.get("/folders/Objects")
        self.assertEqual(status, 200)
        self.assertEqual(body["id"], F_OBJECTS)
        self.assertEqual(body["count"], 3)
        self.assertEqual(len(body["items"]), 3)
        self.assertEqual(body["folderType"], "object")
        self.assertEqual(body["folderTypeLabel"], "物件")
        status, body = self.get(f"/folders/{ROOT_ID}")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["children"]), 13)
        status, body = self.get("/folders/Clothes")
        self.assertEqual(body["count"], 4)
        self.assertEqual(len(body["wornIds"]), 3)  # shirt + shoes + pants

    def test_unknown_folder_404(self):
        status, body = self.get("/folders/Nope")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "unknown_folder")

    # -- items -------------------------------------------------------------
    def test_items_filters(self):
        status, body = self.get("/items", "folder=Objects")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 3)
        status, body = self.get("/items", "folder=Objects&type=object")
        self.assertEqual(body["total"], 3)
        status, body = self.get("/items", "type=mesh")
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["items"][0]["assetTypeCode"], 49)
        status, body = self.get("/items", "worn=1")
        self.assertEqual(body["total"], 5)
        status, body = self.get("/items", "worn=0")
        self.assertEqual(body["total"], 17)
        status, body = self.get("/items", "q=灯塔")
        self.assertEqual(body["total"], 3)
        status, body = self.get("/items", "limit=5&offset=20")
        self.assertEqual((body["total"], body["count"]), (22, 2))
        status, body = self.get("/items", "limit=0")
        self.assertEqual(status, 400)
        status, body = self.get("/items", "worn=maybe")
        self.assertEqual(status, 400)
        status, body = self.get("/items")
        self.assertEqual(body["total"], 22)

    def test_item_detail_rights(self):
        # 灯芯绒外套: next owner gets copy+modify but not transfer
        status, body = self.get("/items/a0000000-0000-4000-8000-000000000004")
        self.assertEqual(status, 200)
        self.assertEqual(body["name"], "灯芯绒外套")
        self.assertEqual(body["saleType"], "original")
        self.assertEqual(body["price"], 120)
        self.assertTrue(body["forSale"])
        self.assertEqual(set(body["rights"]["nextOwner"]), {"copy", "modify"})
        self.assertEqual(body["folder"]["name"], "Clothes")
        self.assertFalse(body["worn"])

        # 观海长椅（可坐）: everyone cannot modify
        status, chair = self.get("/items/a0000000-0000-4000-8000-000000000010")
        self.assertEqual(status, 200)
        self.assertNotIn("modify", chair["rights"]["everyone"])
        self.assertIn("modify", chair["rights"]["owner"])

        # worn item resolves its slot
        status, shirt = self.get("/items/a0000000-0000-4000-8000-000000000001")
        self.assertTrue(shirt["worn"])
        self.assertEqual(shirt["slot"], "shirt")

        # 灯塔模型: copy for sale with resale permissions
        status, lm = self.get("/items/a0000000-0000-4000-8000-000000000022")
        self.assertEqual(lm["assetType"], "mesh")
        self.assertEqual((lm["saleType"], lm["price"]), ("copy", 240))
        self.assertEqual(set(lm["rights"]["everyone"]), {"copy", "transfer"})

    def test_unknown_item_404(self):
        status, body = self.get("/items/a0000000-0000-4000-8000-000000000999")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "unknown_item")

    def test_search(self):
        status, body = self.get("/search", "q=灯塔")
        self.assertEqual(status, 200)
        self.assertEqual(body["query"], "灯塔")
        self.assertEqual(body["total"], 3)
        names = {i["name"] for i in body["items"]}
        self.assertIn("灯塔模型（LOD2）", names)
        status, body = self.get("/search", "q=")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "bad_query")
        status, body = self.get("/search", "q=长椅&limit=1")
        self.assertEqual(body["count"], 1)
        self.assertGreaterEqual(body["total"], 1)

    # -- worn --------------------------------------------------------------
    def test_worn_view_slots(self):
        status, body = self.get("/worn")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 5)
        self.assertEqual([e["slot"] for e in body["items"]], ["skin", "hair", "shirt", "pants", "shoes"])
        for entry in body["items"]:
            self.assertIn("item", entry)
            self.assertIn("permissions", entry)
            self.assertEqual(entry["item"]["inventoryType"], "wearable")
        pants = next(e for e in body["items"] if e["slot"] == "pants")
        self.assertEqual(pants["item"]["name"], "直筒牛仔裤")

    # -- HTTP contract -----------------------------------------------------
    def test_method_not_allowed_and_unknown_route(self):
        resp = call(self.app, "POST", "/items")
        self.assertEqual(resp.status, 405)
        self.assertEqual(resp.payload["error"], "method_not_allowed")
        resp = call(self.app, "DELETE", "/worn")
        self.assertEqual(resp.status, 405)
        resp = call(self.app, "GET", "/does-not-exist")
        self.assertEqual(resp.status, 404)
        self.assertEqual(resp.payload["error"], "not_found")

    def test_seed_folder_ids_are_stable(self):
        cats = self.service.store.load_categories()
        ids = {c.id for c in cats}
        self.assertIn(ROOT_ID, ids)
        self.assertIn(F_OUTFITS, ids)
        self.assertIn(F_CLOTHES, ids)
        self.assertIn(F_SCRIPTS, ids)
        self.assertEqual(len(ids), 15)


if __name__ == "__main__":
    unittest.main(verbosity=2)