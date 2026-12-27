"""Unit tests for the marketplace extension (wv_marketplace)."""
import os
import shutil
import sqlite3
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

from wv_marketplace.api import build_app  # noqa: E402
from wv_marketplace.model import (  # noqa: E402
    RECEIVED_ITEMS_FOLDER, Delivery, Listing, Order, ValidationError,
)
from wv_marketplace.seed import DELIVERY_IDS, LISTING_IDS, ORDER_IDS  # noqa: E402
from wv_marketplace.service import MarketplaceService  # noqa: E402

EXPECTED_SUMMARY = "5 件挂牌 · L$180–L$1600 · 3 笔订单（2 已投递）"
ITEM_UUID = "a0000000-0000-4000-8000-0000000000aa"


def call(app, method, path, query=None):
    qs = parse_qs(query or "", keep_blank_values=True)
    return app.dispatch(Request(method, path, qs, {}, b""))


def make_listing(**kw):
    base = dict(id=LISTING_IDS[0], title="Skins-Bundle-And-Shape", price=1600, seller="Atelier Miku", rating=4.8)
    base.update(kw)
    return Listing(**base)


def make_order(**kw):
    base = dict(id=ORDER_IDS[0], listing_id=LISTING_IDS[0], buyer="sandbox.buyer", quantity=1, unit_price=1600)
    base.update(kw)
    return Order(**base)


def make_delivery(**kw):
    base = dict(id=DELIVERY_IDS[0], order_id=ORDER_IDS[0], listing_id=LISTING_IDS[0], recipient="sandbox.buyer")
    base.update(kw)
    return Delivery(**base)


class MarketplaceModelTests(unittest.TestCase):
    # -- Listing -----------------------------------------------------------
    def test_listing_valid(self):
        make_listing().validate()
        doc = make_listing().to_dict()
        self.assertEqual(doc["deliveryMethod"], "direct_delivery")
        self.assertEqual(doc["currency"], "L$")
        self.assertEqual(doc["status"], "active")

    def test_listing_invalid(self):
        bad = [
            dict(id="bad"),
            dict(title=""),
            dict(title="x" * 128),
            dict(price=-1),
            dict(price=True),
            dict(price=1_000_000),
            dict(seller=""),
            dict(currency="USD"),
            dict(rating=5.1),
            dict(rating=-0.1),
            dict(status="sold_out"),
            dict(delivery_method="teleport"),
            dict(category=""),
        ]
        for kw in bad:
            with self.subTest(kw=kw):
                with self.assertRaises(ValidationError):
                    make_listing(**kw).validate()

    # -- Order: 下单 -> 扣款 -> 投递 -------------------------------------
    def test_order_happy_path_sandbox(self):
        o = make_order(quantity=2, unit_price=180)
        self.assertEqual(o.total_price, 360)
        self.assertTrue(o.is_sandbox)
        o.validate()  # pending: no paidAt required yet
        o.transition("paid", 1000)
        self.assertEqual(o.status, "paid")
        self.assertEqual(o.paid_at, 1000)
        self.assertEqual(o.payment_ref, "sandbox-pay-000001")
        o.validate()
        o.transition("delivering", 1010)
        o.validate()
        o.transition("delivered", 1012)
        self.assertEqual((o.status, o.delivered_at), ("delivered", 1012))
        o.validate()
        doc = o.to_dict()
        self.assertEqual((doc["totalPrice"], doc["mode"], doc["sandbox"]), (360, "sandbox", True))
        self.assertEqual(doc["paymentRef"], "sandbox-pay-000001")

    def test_order_live_requires_payment_ref(self):
        o = make_order(mode="live")
        with self.assertRaises(ValidationError):
            o.transition("paid", 1000)
        self.assertEqual(o.status, "pending")
        o.transition("paid", 1000, payment_ref="sl-txn-77")
        self.assertEqual(o.payment_ref, "sl-txn-77")
        self.assertFalse(o.to_dict()["sandbox"])
        o.validate()

    def test_order_illegal_transitions(self):
        o = make_order()
        with self.assertRaises(ValidationError):
            o.transition("delivering", 1)   # must be paid first
        with self.assertRaises(ValidationError):
            o.transition("delivered", 1)
        o.transition("cancelled", 1)
        for to in ("paid", "delivering", "delivered", "failed", "cancelled"):
            with self.assertRaises(ValidationError):
                o.transition(to, 2)
        o2 = make_order(id=ORDER_IDS[1])
        o2.transition("paid", 1)
        o2.transition("failed", 2)
        with self.assertRaises(ValidationError):
            o2.transition("delivered", 3)   # failed is terminal
        o3 = make_order(id=ORDER_IDS[2])
        o3.transition("paid", 1)
        o3.transition("delivered", 2)       # paid -> delivered directly (DD instant)
        self.assertEqual(o3.delivered_at, 2)

    def test_order_validation(self):
        ok = make_order()
        ok.validate()
        make_order(status="delivered", paid_at=1, delivered_at=2).validate()
        bad = [
            dict(id="bad"),
            dict(listing_id="bad"),
            dict(buyer=""),
            dict(quantity=0),
            dict(quantity=101),
            dict(quantity=True),
            dict(unit_price=-5),
            dict(unit_price=999_999, quantity=2),
            dict(currency="USD"),
            dict(status="shipped"),
            dict(mode="beta"),
            dict(status="paid", paid_at=0),                    # paid without paidAt
            dict(status="delivered", paid_at=1, delivered_at=0),  # delivered without deliveredAt
            dict(status="paid", paid_at=1, payment_ref="real-card-1"),  # sandbox ref must be sandbox-*
        ]
        for kw in bad:
            with self.subTest(kw=kw):
                with self.assertRaises(ValidationError):
                    make_order(**kw).validate()

    # -- Delivery (Direct Delivery -> Received Items) ----------------------
    def test_delivery_lifecycle(self):
        d = make_delivery()
        d.validate()
        self.assertEqual((d.folder, d.method, d.mode), (RECEIVED_ITEMS_FOLDER, "direct_delivery", "sandbox"))
        d.mark_delivered(2000, ITEM_UUID)
        self.assertEqual((d.status, d.inventory_item_id, d.delivered_at, d.attempts), ("delivered", ITEM_UUID, 2000, 1))
        self.assertEqual(d.error, "")
        d.validate()
        with self.assertRaises(ValidationError):
            d.mark_delivered(2001, ITEM_UUID)   # already completed
        with self.assertRaises(ValidationError):
            d.mark_failed(2001, "late")

        f = make_delivery(id=DELIVERY_IDS[1])
        f.mark_failed(1, " inventory folder full ")
        self.assertEqual((f.status, f.error, f.attempts), ("failed", "inventory folder full", 1))
        f.validate()
        f.mark_delivered(2, ITEM_UUID)          # retry succeeds, clears error
        self.assertEqual((f.status, f.error, f.attempts), ("delivered", "", 2))

    def test_delivery_validation(self):
        make_delivery().validate()
        make_delivery(status="delivered", inventory_item_id=ITEM_UUID, delivered_at=1, attempts=1).validate()
        make_delivery(status="failed", error="boom", attempts=1).validate()
        bad = [
            dict(id="bad"),
            dict(order_id="bad"),
            dict(listing_id="bad"),
            dict(recipient=""),
            dict(folder=""),
            dict(method="email"),
            dict(status="lost"),
            dict(mode="beta"),
            dict(status="delivered", delivered_at=1),                         # no inventory item
            dict(status="delivered", inventory_item_id=ITEM_UUID),            # no deliveredAt
            dict(status="delivered", inventory_item_id="not-uuid", delivered_at=1),
            dict(status="failed", error=""),                                  # failed needs error
            dict(attempts=-1),
        ]
        for kw in bad:
            with self.subTest(kw=kw):
                with self.assertRaises(ValidationError):
                    make_delivery(**kw).validate()
        with self.assertRaises(ValidationError):
            make_delivery().mark_delivered(1, "not-uuid")
        with self.assertRaises(ValidationError):
            make_delivery().mark_failed(1, "   ")


class MarketplaceServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wv-marketplace-test-")
        self.service = MarketplaceService(self.tmp)
        self.app = build_app(self.service, "0.2.0")

    def tearDown(self):
        self.service.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def get(self, path, query=None):
        resp = call(self.app, "GET", path, query)
        return resp.status, resp.payload

    # -- seeding / storage -------------------------------------------------
    def test_seeded_once_and_persisted(self):
        db_path = os.path.join(self.tmp, "marketplace.sqlite3")
        self.assertTrue(os.path.isfile(db_path))
        self.assertEqual(self.service.summary_text(), EXPECTED_SUMMARY)
        again = MarketplaceService(self.tmp)
        try:
            s = again.stats()
            self.assertEqual((s["listings"], s["orders"], s["deliveries"]), (5, 3, 3))
            self.assertEqual((s["deliveredOrders"], s["paidOrders"], s["queuedDeliveries"]), (2, 1, 1))
            self.assertEqual(again.summary_text(), EXPECTED_SUMMARY)
        finally:
            again.close()

    def test_sqlite_wal_and_schema_guards(self):
        row = self.service.store._db.execute("PRAGMA journal_mode").fetchone()
        self.assertEqual(row[0].lower(), "wal")
        raw = sqlite3.connect(self.service.store.path)
        raw.execute("PRAGMA foreign_keys=ON")
        try:
            # schema-level guards: mode/status CHECK constraints + FK
            with self.assertRaises(sqlite3.IntegrityError):
                raw.execute("INSERT INTO orders(id, listing_id, buyer, quantity, unit_price, status, mode)"
                            " VALUES('x', ?, 'b', 1, 1, 'pending', 'beta')", (LISTING_IDS[0],))
            with self.assertRaises(sqlite3.IntegrityError):
                raw.execute("INSERT INTO deliveries(id, order_id, listing_id, recipient, mode)"
                            " VALUES('y', 'no-such-order', ?, 'r', 'sandbox')", (LISTING_IDS[0],))
            with self.assertRaises(sqlite3.IntegrityError):
                raw.execute("INSERT INTO orders(id, listing_id, buyer, quantity, unit_price, mode)"
                            " VALUES('z', ?, 'b', 0, 1, 'sandbox')", (LISTING_IDS[0],))
            cols = {r[1] for r in raw.execute("PRAGMA table_info(orders)")}
            self.assertTrue({"payment_ref", "paid_at", "delivered_at", "mode"} <= cols)
            dcols = {r[1] for r in raw.execute("PRAGMA table_info(deliveries)")}
            self.assertTrue({"folder", "inventory_item_id", "attempts", "error", "mode"} <= dcols)
            n = raw.execute("SELECT count(*) FROM orders WHERE mode = 'live'").fetchone()[0]
            self.assertEqual(n, 0)
        finally:
            raw.close()

    def test_summary_and_health(self):
        status, body = self.get("/summary")
        self.assertEqual(status, 200)
        self.assertEqual((body["listings"], body["minPrice"], body["maxPrice"]), (5, 180, 1600))
        self.assertEqual((body["orders"], body["deliveredOrders"], body["paidOrders"]), (3, 2, 1))
        self.assertEqual((body["deliveries"], body["deliveredDeliveries"], body["queuedDeliveries"]), (3, 2, 1))
        self.assertEqual((body["sandboxOrders"], body["liveOrders"]), (3, 0))
        self.assertEqual(body["text"], EXPECTED_SUMMARY)
        status, body = self.get("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["id"], "marketplace")
        self.assertEqual(body["summary"], EXPECTED_SUMMARY)

    # -- listings ----------------------------------------------------------
    def test_listings_filters_and_sort(self):
        status, body = self.get("/listings")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 5)
        self.assertEqual([l["price"] for l in body["listings"]], [1600, 560, 360, 180, 240])

        status, body = self.get("/listings", "q=skin")
        self.assertEqual({l["title"] for l in body["listings"]}, {"Skins-Bundle-And-Shape", "Summer Skin Pack"})
        status, body = self.get("/listings", "maxPrice=400")
        self.assertEqual({l["price"] for l in body["listings"]}, {360, 180, 240})
        status, body = self.get("/listings", "minPrice=300&maxPrice=600")
        self.assertEqual([l["price"] for l in body["listings"]], [560, 360])
        status, body = self.get("/listings", "category=cosmetics")
        self.assertEqual([l["title"] for l in body["listings"]], ["Matte Lipstick Set"])
        status, body = self.get("/listings", "status=unlisted")
        self.assertEqual(body["total"], 0)

        status, body = self.get("/listings", "sort=price_asc")
        self.assertEqual([l["price"] for l in body["listings"]], [180, 240, 360, 560, 1600])
        status, body = self.get("/listings", "sort=price_desc")
        self.assertEqual([l["price"] for l in body["listings"]], [1600, 560, 360, 240, 180])
        status, body = self.get("/listings", "sort=rating_desc")
        self.assertEqual(body["listings"][0]["title"], "Matte Lipstick Set")
        status, body = self.get("/listings", "sort=title_asc")
        self.assertEqual(body["listings"][0]["title"], "Avatar Shape Pack")
        status, body = self.get("/listings", "sort=newest")
        self.assertEqual(body["listings"][0]["title"], "Island Hammock")

        status, body = self.get("/listings", "sort=cheapest")
        self.assertEqual((status, body["error"]), (400, "bad_sort"))
        status, body = self.get("/listings", "maxPrice=abc")
        self.assertEqual((status, body["error"]), (400, "bad_maxPrice"))
        status, body = self.get("/listings", "minPrice=-1")
        self.assertEqual((status, body["error"]), (400, "bad_minPrice"))

    def test_listing_detail(self):
        status, body = self.get(f"/listings/{LISTING_IDS[4]}")
        self.assertEqual(status, 200)
        self.assertEqual(body["title"], "Island Hammock")
        self.assertEqual(body["orderIds"], [ORDER_IDS[2]])
        self.assertEqual(body["deliveredCount"], 0)
        status, body = self.get(f"/listings/{LISTING_IDS[3]}")
        self.assertEqual(body["deliveredCount"], 1)
        status, body = self.get(f"/listings/{LISTING_IDS[2]}")
        self.assertEqual(body["deliveredCount"], 1)
        status, body = self.get("/listings/b2000000-0000-4000-8000-000000000099")
        self.assertEqual((status, body["error"]), (404, "unknown_listing"))

    # -- orders ------------------------------------------------------------
    def test_orders_and_filters(self):
        status, body = self.get("/orders")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 3)
        # newest first
        self.assertEqual([o["id"] for o in body["orders"]], [ORDER_IDS[2], ORDER_IDS[1], ORDER_IDS[0]])
        self.assertEqual(body["grossTotal"], 180 + 360 + 240)
        first = body["orders"][0]
        self.assertEqual((first["status"], first["mode"], first["sandbox"], first["paymentRef"]),
                         ("paid", "sandbox", True, "sandbox-pay-000003"))
        self.assertEqual(first["listingTitle"], "Island Hammock")
        self.assertEqual(len(first["deliveries"]), 1)
        self.assertEqual(first["deliveries"][0]["status"], "queued")

        status, body = self.get("/orders", "status=delivered")
        self.assertEqual(body["total"], 2)
        self.assertEqual(body["grossTotal"], 540)
        status, body = self.get("/orders", "status=paid")
        self.assertEqual([o["id"] for o in body["orders"]], [ORDER_IDS[2]])
        status, body = self.get("/orders", "mode=sandbox")
        self.assertEqual(body["total"], 3)
        status, body = self.get("/orders", "mode=live")
        self.assertEqual(body["total"], 0)
        status, body = self.get("/orders", f"listingId={LISTING_IDS[4]}")
        self.assertEqual([o["id"] for o in body["orders"]], [ORDER_IDS[2]])
        status, body = self.get("/orders", "status=shipped")
        self.assertEqual((status, body["error"]), (400, "bad_query"))
        status, body = self.get("/orders", "mode=beta")
        self.assertEqual(status, 400)

    def test_order_detail(self):
        status, body = self.get(f"/orders/{ORDER_IDS[0]}")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "delivered")
        self.assertEqual(body["listingTitle"], "Matte Lipstick Set")
        self.assertEqual((body["quantity"], body["unitPrice"], body["totalPrice"]), (1, 180, 180))
        self.assertEqual(body["paidAt"], 1766971005)
        self.assertEqual(body["deliveredAt"], 1766971012)
        self.assertEqual(len(body["deliveries"]), 1)
        d = body["deliveries"][0]
        self.assertEqual((d["id"], d["status"], d["folder"]), (DELIVERY_IDS[0], "delivered", "Received Items"))
        status, body = self.get("/orders/0d000000-0000-4000-8000-000000000099")
        self.assertEqual((status, body["error"]), (404, "unknown_order"))

    # -- deliveries --------------------------------------------------------
    def test_deliveries(self):
        status, body = self.get("/deliveries")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 3)
        status, body = self.get("/deliveries", "status=delivered")
        self.assertEqual(body["total"], 2)
        for d in body["deliveries"]:
            self.assertEqual((d["method"], d["folder"], d["attempts"]), ("direct_delivery", "Received Items", 1))
            self.assertTrue(d["inventoryItemId"].startswith("a0000000-"))
            self.assertTrue(d["sandbox"])
        status, body = self.get("/deliveries", "status=queued")
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["deliveries"][0]["orderId"], ORDER_IDS[2])
        self.assertEqual(body["deliveries"][0]["inventoryItemId"], "")
        status, body = self.get("/deliveries", f"orderId={ORDER_IDS[1]}")
        self.assertEqual([d["id"] for d in body["deliveries"]], [DELIVERY_IDS[1]])
        status, body = self.get("/deliveries", "mode=live")
        self.assertEqual(body["total"], 0)
        status, body = self.get("/deliveries", "status=lost")
        self.assertEqual(status, 400)

        status, body = self.get(f"/deliveries/{DELIVERY_IDS[2]}")
        self.assertEqual(status, 200)
        self.assertEqual((body["status"], body["attempts"], body["mode"]), ("queued", 0, "sandbox"))
        status, body = self.get("/deliveries/de100000-0000-4000-8000-000000000099")
        self.assertEqual((status, body["error"]), (404, "unknown_delivery"))

    def test_http_contract(self):
        resp = call(self.app, "POST", "/orders")
        self.assertEqual(resp.status, 405)
        self.assertEqual(resp.payload["error"], "method_not_allowed")
        resp = call(self.app, "GET", "/nope")
        self.assertEqual((resp.status, resp.payload["error"]), (404, "not_found"))


if __name__ == "__main__":
    unittest.main(verbosity=2)