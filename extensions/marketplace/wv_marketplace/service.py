"""MarketplaceService — read-only listings / orders / deliveries queries."""
from __future__ import annotations

import os
import threading
import time
from typing import List, Optional

from wv_ext import bad_request, not_found

from .model import (
    DELIVERY_STATUSES, ORDER_STATUSES, TRANSACTION_MODES, Delivery, Listing, Order,
)
from .seed import default_marketplace
from .store import MarketplaceStore

EXT_ID = "marketplace"
SORTS = ("default", "price_asc", "price_desc", "rating_desc", "title_asc", "newest")


def default_data_dir(ext_id: str = EXT_ID) -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "webviewer", "ext-data", ext_id)


class MarketplaceService:
    def __init__(self, data_dir: Optional[str] = None, auto_seed: bool = True, clock=time.time):
        self.data_dir = data_dir or default_data_dir()
        self._clock = clock
        self._lock = threading.RLock()
        self.store = MarketplaceStore(self.data_dir)
        if auto_seed and not self.store.is_seeded():
            listings, orders, deliveries = default_marketplace()
            self.store.seed(listings, orders, deliveries, int(self._clock()))

    def close(self) -> None:
        with self._lock:
            self.store.close()

    # ---- summary ---------------------------------------------------------
    def stats(self) -> dict:
        with self._lock:
            listings = self.store.load_listings()
            orders = self.store.load_orders()
            deliveries = self.store.load_deliveries()
        prices = [l.price for l in listings] or [0]
        return {
            "listings": len(listings),
            "activeListings": sum(1 for l in listings if l.status == "active"),
            "minPrice": min(prices),
            "maxPrice": max(prices),
            "orders": len(orders),
            "deliveredOrders": sum(1 for o in orders if o.status == "delivered"),
            "paidOrders": sum(1 for o in orders if o.status in ("paid", "delivering")),
            "sandboxOrders": sum(1 for o in orders if o.mode == "sandbox"),
            "liveOrders": sum(1 for o in orders if o.mode == "live"),
            "deliveries": len(deliveries),
            "deliveredDeliveries": sum(1 for d in deliveries if d.status == "delivered"),
            "queuedDeliveries": sum(1 for d in deliveries if d.status == "queued"),
        }

    def summary_text(self) -> str:
        s = self.stats()
        return (f"{s['listings']} 件挂牌 · L${s['minPrice']}–L${s['maxPrice']} · "
                f"{s['orders']} 笔订单（{s['deliveredOrders']} 已投递）")

    def summary(self) -> dict:
        s = self.stats()
        return {"id": EXT_ID, "text": self.summary_text(), **s}

    # ---- listings --------------------------------------------------------
    def listings(self, q: Optional[str] = None, max_price: Optional[int] = None, min_price: Optional[int] = None,
                 sort: Optional[str] = None, category: Optional[str] = None,
                 status: Optional[str] = None) -> dict:
        with self._lock:
            rows: List[Listing] = self.store.load_listings()
        if status:
            rows = [l for l in rows if l.status == status]
        if category:
            low_cat = category.casefold()
            rows = [l for l in rows if l.category.casefold() == low_cat]
        needle = (q or "").strip().casefold()
        if needle:
            rows = [
                l for l in rows
                if needle in l.title.casefold() or needle in l.description.casefold() or needle in l.seller.casefold()
            ]
        if max_price is not None:
            rows = [l for l in rows if l.price <= max_price]
        if min_price is not None:
            rows = [l for l in rows if l.price >= min_price]
        key = (sort or "default").lower()
        if key not in SORTS:
            raise bad_request("bad_sort", f"sort must be one of {list(SORTS)}")
        if key == "price_asc":
            rows.sort(key=lambda l: (l.price, l.title.casefold()))
        elif key == "price_desc":
            rows.sort(key=lambda l: (-l.price, l.title.casefold()))
        elif key == "rating_desc":
            rows.sort(key=lambda l: (-float(l.rating), l.title.casefold()))
        elif key == "title_asc":
            rows.sort(key=lambda l: l.title.casefold())
        elif key == "newest":
            rows.sort(key=lambda l: (-l.created_at, l.id))
        return {"total": len(rows), "listings": [l.to_dict() for l in rows]}

    def listing(self, listing_id: str) -> dict:
        with self._lock:
            listings = self.store.load_listings()
            orders = self.store.load_orders()
            deliveries = self.store.load_deliveries()
        hit = next((l for l in listings if l.id == listing_id), None)
        if hit is None:
            raise not_found("unknown_listing", f"unknown listing: {listing_id}")
        mine = [o for o in orders if o.listing_id == hit.id]
        doc = hit.to_dict()
        doc["orderIds"] = [o.id for o in mine]
        doc["deliveredCount"] = sum(1 for d in deliveries if d.listing_id == hit.id and d.status == "delivered")
        return doc

    # ---- orders ----------------------------------------------------------
    @staticmethod
    def _listing_titles(listings: List[Listing]) -> dict:
        return {l.id: l.title for l in listings}

    def orders(self, status: Optional[str] = None, mode: Optional[str] = None,
               listing_id: Optional[str] = None, buyer: Optional[str] = None) -> dict:
        if status and status not in ORDER_STATUSES:
            raise bad_request("bad_query", f"status must be one of {list(ORDER_STATUSES)}")
        if mode and mode not in TRANSACTION_MODES:
            raise bad_request("bad_query", f"mode must be one of {list(TRANSACTION_MODES)}")
        with self._lock:
            orders = self.store.load_orders()
            titles = self._listing_titles(self.store.load_listings())
            deliveries = self.store.load_deliveries()
        rows = orders
        if status:
            rows = [o for o in rows if o.status == status]
        if mode:
            rows = [o for o in rows if o.mode == mode]
        if listing_id:
            rows = [o for o in rows if o.listing_id == listing_id]
        if buyer:
            needle_b = buyer.strip().casefold()
            rows = [o for o in rows if needle_b in o.buyer.casefold()]
        rows = sorted(rows, key=lambda o: (-o.created_at, o.id))
        by_order = {}
        for d in deliveries:
            by_order.setdefault(d.order_id, []).append(d)
        out = []
        for o in rows:
            doc = o.to_dict()
            doc["listingTitle"] = titles.get(o.listing_id, "")
            doc["deliveries"] = [d.to_dict() for d in by_order.get(o.id, [])]
            out.append(doc)
        return {
            "total": len(out),
            "orders": out,
            "grossTotal": sum(o.total_price for o in rows if o.status not in ("cancelled", "pending")),
        }

    def order(self, order_id: str) -> dict:
        with self._lock:
            orders = self.store.load_orders()
            titles = self._listing_titles(self.store.load_listings())
            deliveries = self.store.load_deliveries()
        hit = next((o for o in orders if o.id == order_id), None)
        if hit is None:
            raise not_found("unknown_order", f"unknown order: {order_id}")
        doc = hit.to_dict()
        doc["listingTitle"] = titles.get(hit.listing_id, "")
        doc["deliveries"] = [d.to_dict() for d in deliveries if d.order_id == hit.id]
        return doc

    # ---- deliveries (Direct Delivery -> Received Items) ------------------
    def deliveries(self, status: Optional[str] = None, order_id: Optional[str] = None,
                   mode: Optional[str] = None) -> dict:
        if status and status not in DELIVERY_STATUSES:
            raise bad_request("bad_query", f"status must be one of {list(DELIVERY_STATUSES)}")
        if mode and mode not in TRANSACTION_MODES:
            raise bad_request("bad_query", f"mode must be one of {list(TRANSACTION_MODES)}")
        with self._lock:
            rows = self.store.load_deliveries()
        if status:
            rows = [d for d in rows if d.status == status]
        if order_id:
            rows = [d for d in rows if d.order_id == order_id]
        if mode:
            rows = [d for d in rows if d.mode == mode]
        return {"total": len(rows), "deliveries": [d.to_dict() for d in rows]}

    def delivery(self, delivery_id: str) -> dict:
        with self._lock:
            rows = self.store.load_deliveries()
        hit = next((d for d in rows if d.id == delivery_id), None)
        if hit is None:
            raise not_found("unknown_delivery", f"unknown delivery: {delivery_id}")
        return hit.to_dict()