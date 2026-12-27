"""SQLite persistence for the marketplace extension (marketplace.sqlite3).

Tables mirror the SL fulfilment pipeline:
  listings   — browse/search catalogue (price in L$, delivery_method)
  orders     — place order → charge (paid_at, payment_ref) → delivered_at
  deliveries — Direct Delivery records: one row per attempt, target folder
               "Received Items" + resulting inventory_item_id
Both orders and deliveries carry `mode` ('sandbox' | 'live') so real SL
transactions can share the schema with the demo sandbox wallet.
"""
from __future__ import annotations

import os
from typing import Iterable, List, Optional

from wv_ext import open_sqlite

from .model import Delivery, Listing, Order, SandboxWallet

SCHEMA_VERSION = 1
DB_FILENAME = "marketplace.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS listings (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    price           INTEGER NOT NULL CHECK (price >= 0),
    currency        TEXT NOT NULL DEFAULT 'L$',
    seller          TEXT NOT NULL,
    rating          REAL NOT NULL DEFAULT 0,
    category        TEXT NOT NULL DEFAULT 'general',
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'unlisted')),
    delivery_method TEXT NOT NULL DEFAULT 'direct_delivery'
                    CHECK (delivery_method IN ('direct_delivery', 'legacy_box')),
    description     TEXT NOT NULL DEFAULT '',
    created_at      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_listings_status ON listings(status);
CREATE TABLE IF NOT EXISTS orders (
    id           TEXT PRIMARY KEY,
    listing_id   TEXT NOT NULL REFERENCES listings(id),
    buyer        TEXT NOT NULL,
    quantity     INTEGER NOT NULL CHECK (quantity >= 1),
    unit_price   INTEGER NOT NULL CHECK (unit_price >= 0),
    currency     TEXT NOT NULL DEFAULT 'L$',
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'paid', 'delivering', 'delivered', 'failed', 'cancelled')),
    mode         TEXT NOT NULL DEFAULT 'sandbox' CHECK (mode IN ('sandbox', 'live')),
    payment_ref  TEXT NOT NULL DEFAULT '',
    created_at   INTEGER NOT NULL DEFAULT 0,
    paid_at      INTEGER NOT NULL DEFAULT 0,
    delivered_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_orders_listing ON orders(listing_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE TABLE IF NOT EXISTS deliveries (
    id                TEXT PRIMARY KEY,
    order_id          TEXT NOT NULL REFERENCES orders(id),
    listing_id        TEXT NOT NULL REFERENCES listings(id),
    recipient         TEXT NOT NULL,
    method            TEXT NOT NULL DEFAULT 'direct_delivery'
                      CHECK (method IN ('direct_delivery', 'legacy_box')),
    folder            TEXT NOT NULL DEFAULT 'Received Items',
    mode              TEXT NOT NULL DEFAULT 'sandbox' CHECK (mode IN ('sandbox', 'live')),
    status            TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'delivered', 'failed')),
    attempts          INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    inventory_item_id TEXT NOT NULL DEFAULT '',
    inventory_synced  INTEGER NOT NULL DEFAULT 0 CHECK (inventory_synced IN (0, 1)),
    inventory_error   TEXT NOT NULL DEFAULT '',
    error             TEXT NOT NULL DEFAULT '',
    created_at        INTEGER NOT NULL DEFAULT 0,
    delivered_at      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_deliveries_order ON deliveries(order_id);
CREATE INDEX IF NOT EXISTS idx_deliveries_status ON deliveries(status);
CREATE TABLE IF NOT EXISTS wallet (
    id      INTEGER PRIMARY KEY CHECK (id = 1),
    balance INTEGER NOT NULL CHECK (balance >= 0),
    currency TEXT NOT NULL DEFAULT 'L$'
);
"""


class MarketplaceStore:
    def __init__(self, data_dir: str, filename: str = DB_FILENAME):
        self.data_dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, filename)
        self._db = open_sqlite(self.path)
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(_SCHEMA)
        self._migrate()
        self._db.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
        self._db.commit()

    def _migrate(self) -> None:
        """Add the inventory-sync columns to databases created by 0.3.x."""
        cols = {r["name"] for r in self._db.execute("PRAGMA table_info(deliveries)").fetchall()}
        with self._db:
            if "inventory_synced" not in cols:
                self._db.execute("ALTER TABLE deliveries ADD COLUMN inventory_synced INTEGER NOT NULL DEFAULT 0")
            if "inventory_error" not in cols:
                self._db.execute("ALTER TABLE deliveries ADD COLUMN inventory_error TEXT NOT NULL DEFAULT ''")

    def close(self) -> None:
        try:
            self._db.close()
        except Exception:  # noqa: BLE001 - closing an already-broken handle must not raise
            pass

    def get_meta(self, key: str) -> Optional[str]:
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def is_seeded(self) -> bool:
        return self.get_meta("seeded") == "1"

    def seed(self, listings: Iterable[Listing], orders: Iterable[Order], deliveries: Iterable[Delivery],
             wallet: SandboxWallet, now: int) -> None:
        with self._db:
            self._db.execute("DELETE FROM deliveries")
            self._db.execute("DELETE FROM orders")
            self._db.execute("DELETE FROM listings")
            self._db.execute("DELETE FROM wallet")
            self._db.executemany(
                "INSERT INTO listings(id, title, price, currency, seller, rating, category, status, delivery_method, description, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (l.id, l.title, l.price, l.currency, l.seller, float(l.rating), l.category, l.status,
                     l.delivery_method, l.description, l.created_at)
                    for l in listings
                ],
            )
            self._db.executemany(
                "INSERT INTO orders(id, listing_id, buyer, quantity, unit_price, currency, status, mode, payment_ref,"
                " created_at, paid_at, delivered_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (o.id, o.listing_id, o.buyer, o.quantity, o.unit_price, o.currency, o.status, o.mode,
                     o.payment_ref, o.created_at, o.paid_at, o.delivered_at)
                    for o in orders
                ],
            )
            self._db.executemany(
                "INSERT INTO deliveries(id, order_id, listing_id, recipient, method, folder, mode, status, attempts,"
                " inventory_item_id, inventory_synced, inventory_error, error, created_at, delivered_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (d.id, d.order_id, d.listing_id, d.recipient, d.method, d.folder, d.mode, d.status,
                     d.attempts, d.inventory_item_id, 1 if d.inventory_synced else 0, d.inventory_error,
                     d.error, d.created_at, d.delivered_at)
                    for d in deliveries
                ],
            )
            self._db.execute("INSERT INTO wallet(id, balance, currency) VALUES(1, ?, ?)",
                             (wallet.balance, wallet.currency))
            self._db.execute(
                "INSERT INTO meta(key, value) VALUES('seeded', '1') ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )
            self._db.execute(
                "INSERT INTO meta(key, value) VALUES('seeded_at', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(now),),
            )

    def load_listings(self) -> List[Listing]:
        rows = self._db.execute("SELECT * FROM listings ORDER BY id").fetchall()
        return [
            Listing(
                id=r["id"], title=r["title"], price=r["price"], seller=r["seller"], rating=r["rating"],
                currency=r["currency"], category=r["category"], status=r["status"],
                delivery_method=r["delivery_method"], description=r["description"], created_at=r["created_at"],
            )
            for r in rows
        ]

    def load_orders(self) -> List[Order]:
        rows = self._db.execute("SELECT * FROM orders ORDER BY created_at, id").fetchall()
        return [
            Order(
                id=r["id"], listing_id=r["listing_id"], buyer=r["buyer"], quantity=r["quantity"],
                unit_price=r["unit_price"], status=r["status"], mode=r["mode"], payment_ref=r["payment_ref"],
                created_at=r["created_at"], paid_at=r["paid_at"], delivered_at=r["delivered_at"],
                currency=r["currency"],
            )
            for r in rows
        ]

    def load_deliveries(self) -> List[Delivery]:
        rows = self._db.execute("SELECT * FROM deliveries ORDER BY created_at, id").fetchall()
        return [
            Delivery(
                id=r["id"], order_id=r["order_id"], listing_id=r["listing_id"], recipient=r["recipient"],
                method=r["method"], folder=r["folder"], mode=r["mode"], status=r["status"],
                attempts=r["attempts"], inventory_item_id=r["inventory_item_id"],
                inventory_synced=bool(r["inventory_synced"]), inventory_error=r["inventory_error"],
                error=r["error"], created_at=r["created_at"], delivered_at=r["delivered_at"],
            )
            for r in rows
        ]

    # ---- mutations (write API: place order / charge / deliver / cancel) ---
    def insert_order(self, o: Order) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO orders(id, listing_id, buyer, quantity, unit_price, currency, status, mode, payment_ref,"
                " created_at, paid_at, delivered_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (o.id, o.listing_id, o.buyer, o.quantity, o.unit_price, o.currency, o.status, o.mode,
                 o.payment_ref, o.created_at, o.paid_at, o.delivered_at),
            )

    def update_order(self, o: Order) -> None:
        with self._db:
            cur = self._db.execute(
                "UPDATE orders SET status=?, mode=?, payment_ref=?, paid_at=?, delivered_at=? WHERE id=?",
                (o.status, o.mode, o.payment_ref, o.paid_at, o.delivered_at, o.id),
            )
            if cur.rowcount != 1:
                raise KeyError(f"order not found: {o.id}")

    def insert_delivery(self, d: Delivery) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO deliveries(id, order_id, listing_id, recipient, method, folder, mode, status, attempts,"
                " inventory_item_id, inventory_synced, inventory_error, error, created_at, delivered_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (d.id, d.order_id, d.listing_id, d.recipient, d.method, d.folder, d.mode, d.status,
                 d.attempts, d.inventory_item_id, 1 if d.inventory_synced else 0, d.inventory_error,
                 d.error, d.created_at, d.delivered_at),
            )

    def update_delivery(self, d: Delivery) -> None:
        with self._db:
            cur = self._db.execute(
                "UPDATE deliveries SET status=?, attempts=?, inventory_item_id=?, inventory_synced=?,"
                " inventory_error=?, error=?, delivered_at=? WHERE id=?",
                (d.status, d.attempts, d.inventory_item_id, 1 if d.inventory_synced else 0,
                 d.inventory_error, d.error, d.delivered_at, d.id),
            )
            if cur.rowcount != 1:
                raise KeyError(f"delivery not found: {d.id}")

    def load_wallet(self) -> Optional[SandboxWallet]:
        r = self._db.execute("SELECT balance, currency FROM wallet WHERE id = 1").fetchone()
        if r is None:
            return None
        return SandboxWallet(balance=r["balance"], currency=r["currency"])

    def save_wallet(self, w: SandboxWallet) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO wallet(id, balance, currency) VALUES(1, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET balance=excluded.balance, currency=excluded.currency",
                (w.balance, w.currency),
            )