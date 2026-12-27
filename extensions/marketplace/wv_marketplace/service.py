"""MarketplaceService — read-only listings / orders / deliveries queries."""
from __future__ import annotations

import os
import threading
import time
import uuid
from typing import List, Optional

from wv_ext import ApiError, bad_request, not_found

from .model import (
    DELIVERY_STATUSES, ORDER_STATUSES, QTY_MAX, RECEIVED_ITEMS_FOLDER, TRANSACTION_MODES, Delivery,
    InsufficientFunds, Listing, Order, SandboxWallet, ValidationError,
)
from .received_items import InventoryBridgeError, InventoryReceipts, default_inventory_dir
from .seed import default_marketplace
from .store import MarketplaceStore

EXT_ID = "marketplace"
SORTS = ("default", "price_asc", "price_desc", "rating_desc", "title_asc", "newest")


def default_data_dir(ext_id: str = EXT_ID) -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "webviewer", "ext-data", ext_id)


class MarketplaceService:
    def __init__(self, data_dir: Optional[str] = None, auto_seed: bool = True, clock=time.time,
                 inventory_dir: Optional[str] = None, enable_inventory_bridge: bool = True):
        self.data_dir = data_dir or default_data_dir()
        self._clock = clock
        self._lock = threading.RLock()
        self.inventory_dir = inventory_dir or default_inventory_dir(self.data_dir)
        # Bridge to the sibling inventory extension: delivered items land in Received Items.
        self.receipts = InventoryReceipts(self.inventory_dir) if enable_inventory_bridge else None
        self.store = MarketplaceStore(self.data_dir)
        if auto_seed and not self.store.is_seeded():
            listings, orders, deliveries, wallet = default_marketplace()
            self.store.seed(listings, orders, deliveries, wallet, int(self._clock()))

    def close(self) -> None:
        with self._lock:
            self.store.close()

    # ---- summary ---------------------------------------------------------
    def stats(self) -> dict:
        with self._lock:
            listings = self.store.load_listings()
            orders = self.store.load_orders()
            deliveries = self.store.load_deliveries()
            wallet = self.store.load_wallet()
        prices = [l.price for l in listings] or [0]
        return {
            "sandboxBalance": wallet.balance if wallet else 0,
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
            "inventorySynced": sum(1 for d in deliveries if d.status == "delivered" and d.inventory_synced),
            "inventoryUnsynced": sum(1 for d in deliveries if d.status == "delivered" and not d.inventory_synced),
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

    # ---- sandbox wallet --------------------------------------------------
    def wallet(self) -> dict:
        with self._lock:
            w = self.store.load_wallet()
        if w is None:
            w = SandboxWallet(balance=0)
        return w.to_dict()

    # ---- write API: 下单 -> 扣款 -> Direct Delivery ---------------------
    def place_order(self, payload: dict) -> dict:
        """POST /orders: place order (pending) → charge sandbox wallet (paid) →
        queue Direct Delivery (delivering) → deliver into Received Items (delivered)."""
        if not isinstance(payload, dict):
            raise bad_request("bad_json", "body must be a JSON object")
        listing_id = payload.get("listingId")
        if not isinstance(listing_id, str) or not listing_id.strip():
            raise bad_request("bad_listing", "listingId is required")
        quantity = payload.get("quantity", 1)
        if isinstance(quantity, bool) or not isinstance(quantity, int) or not (1 <= quantity <= QTY_MAX):
            raise bad_request("bad_quantity", f"quantity must be an integer within [1, {QTY_MAX}]")
        mode = payload.get("mode", "sandbox")
        if mode == "live":
            raise ApiError(400, "live_mode_unavailable",
                           "live SL transactions need a real SL session; this sidecar only settles in sandbox mode")
        if mode != "sandbox":
            raise bad_request("bad_mode", "mode must be 'sandbox' (live is reserved)")
        buyer = payload.get("buyer", "sandbox.buyer")
        if not isinstance(buyer, str) or not buyer.strip() or len(buyer) > 63:
            raise bad_request("bad_buyer", "buyer must be a non-empty string (<= 63 bytes)")

        with self._lock:
            listing = next((l for l in self.store.load_listings() if l.id == listing_id), None)
            if listing is None:
                raise not_found("unknown_listing", f"unknown listing: {listing_id}")
            if listing.status != "active":
                raise ApiError(409, "listing_unlisted", f"listing {listing_id} is {listing.status}")
            wallet = self.store.load_wallet() or SandboxWallet(balance=0)
            now = int(self._clock())

            order = Order(id=str(uuid.uuid4()), listing_id=listing.id, buyer=buyer.strip(),
                          quantity=quantity, unit_price=listing.price, status="pending", mode="sandbox",
                          created_at=now)
            order.validate()
            try:
                wallet.debit(order.total_price)
            except InsufficientFunds as err:
                raise ApiError(402, "insufficient_funds",
                               f"sandbox wallet has L${err.balance}, order needs L${err.required}")
            self.store.save_wallet(wallet)

            payment_ref = f"sandbox-pay-{uuid.uuid4().hex[:12]}"
            order.transition("paid", now, payment_ref=payment_ref)
            order.validate()
            self.store.insert_order(order)

            order.transition("delivering", now)
            order.validate()
            self.store.update_order(order)

            delivery = Delivery(id=str(uuid.uuid4()), order_id=order.id, listing_id=listing.id,
                                recipient=order.buyer, method=listing.delivery_method, folder=RECEIVED_ITEMS_FOLDER,
                                mode=order.mode, status="queued", created_at=now)
            delivery.validate()
            self.store.insert_delivery(delivery)
            self._deliver_locked(order, [delivery], now)
        return self.order(order.id)

    def deliver_order(self, order_id: str) -> dict:
        """POST /orders/<id>/deliver: run (or retry) Direct Delivery for a paid order.
        Idempotent: an already delivered order is returned unchanged."""
        with self._lock:
            orders = self.store.load_orders()
            order = next((o for o in orders if o.id == order_id), None)
            if order is None:
                raise not_found("unknown_order", f"unknown order: {order_id}")
            if order.status == "delivered":
                # already-fully-delivered orders are idempotent, but a delivery that
                # missed the inventory write (bridge down) is retried here
                unsynced = [d for d in self.store.load_deliveries()
                            if d.order_id == order.id and d.status == "delivered" and not d.inventory_synced]
                if unsynced:
                    self._deliver_locked(order, unsynced, int(self._clock()))
                return self.order(order_id)
            if order.status not in ("paid", "delivering"):
                raise ApiError(409, "order_not_deliverable", f"order is {order.status}; only paid/delivering orders can be delivered")
            now = int(self._clock())
            if order.status == "paid":
                order.transition("delivering", now)
                order.validate()
                self.store.update_order(order)
            deliveries = [d for d in self.store.load_deliveries() if d.order_id == order.id]
            pending = [d for d in deliveries if d.status != "delivered"]
            if not pending:
                pending = [Delivery(id=str(uuid.uuid4()), order_id=order.id, listing_id=order.listing_id,
                                    recipient=order.buyer, method="direct_delivery", folder=RECEIVED_ITEMS_FOLDER,
                                    mode=order.mode, status="queued", created_at=now)]
                pending[0].validate()
                self.store.insert_delivery(pending[0])
            self._deliver_locked(order, pending, now)
        return self.order(order.id)

    def cancel_order(self, order_id: str) -> dict:
        """POST /orders/<id>/cancel: cancel a pending/paid order and refund the sandbox wallet.
        Idempotent for an already cancelled order; delivered orders cannot be cancelled."""
        with self._lock:
            orders = self.store.load_orders()
            order = next((o for o in orders if o.id == order_id), None)
            if order is None:
                raise not_found("unknown_order", f"unknown order: {order_id}")
            if order.status == "cancelled":
                return self.order(order_id)
            if order.status not in ("pending", "paid"):
                raise ApiError(409, "order_not_cancellable", f"order is {order.status}; only pending/paid orders can be cancelled")
            now = int(self._clock())
            if order.status == "paid" and order.total_price > 0:
                wallet = self.store.load_wallet() or SandboxWallet(balance=0)
                wallet.credit(order.total_price)
                self.store.save_wallet(wallet)
            order.transition("cancelled", now)
            order.validate()
            self.store.update_order(order)
            for d in self.store.load_deliveries():
                if d.order_id == order.id and d.status == "queued":
                    d.mark_failed(now, "order cancelled")
                    d.validate()
                    self.store.update_delivery(d)
        return self.order(order.id)

    def _deliver_locked(self, order: Order, deliveries: List[Delivery], now: int) -> None:
        """Direct Delivery: mark the delivery delivered and copy it into inventory's Received Items."""
        listings = {l.id: l for l in self.store.load_listings()}
        for d in deliveries:
            if d.status != "delivered":
                item_id = str(uuid.uuid4())  # the new inventory item UUID (same id in inventory)
                d.mark_delivered(now, item_id)
                d.validate()
                self.store.update_delivery(d)
            if not d.inventory_synced:
                self._sync_inventory_locked(order, d, listings.get(d.listing_id))
        if order.status != "delivered":
            order.transition("delivered", now)
            order.validate()
            self.store.update_order(order)

    def _sync_inventory_locked(self, order: Order, d: Delivery, listing: Optional[Listing]) -> None:
        """Write the delivered item into inventory; failures are recorded, never raised."""
        if self.receipts is None:
            return
        try:
            self.receipts.receive(
                item_id=d.inventory_item_id,
                name=listing.title if listing else "Marketplace Item",
                description=f"Direct Delivery · 订单 {order.id}",
                category=listing.category if listing else "",
                created_at=d.delivered_at or int(self._clock()),
            )
        except InventoryBridgeError as err:
            d.mark_inventory_synced(False, str(err))
        except Exception as err:  # noqa: BLE001 - inventory trouble must not roll back a paid delivery
            d.mark_inventory_synced(False, f"{type(err).__name__}: {err}")
        else:
            d.mark_inventory_synced(True)
        d.validate()
        self.store.update_delivery(d)