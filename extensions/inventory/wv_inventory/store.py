"""SQLite persistence for the inventory extension.

One database file per extension data dir (`inventory.sqlite3`). All SL model
objects are serialised into flat tables; permissions are stored as JSON so the
five masks + ids round-trip exactly. Writes go through a single connection
guarded by the service lock; `WITH` transactions keep seeding atomic.
"""
from __future__ import annotations

import json
import os
from typing import Dict, Iterable, List, Optional

from wv_ext import open_sqlite

from .model import Category, Item, Permissions

SCHEMA_VERSION = 1
DB_FILENAME = "inventory.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS categories (
    id             TEXT PRIMARY KEY,
    parent_id      TEXT NOT NULL DEFAULT '',
    name           TEXT NOT NULL,
    folder_type    TEXT NOT NULL,
    preferred_type TEXT NOT NULL DEFAULT '',
    description    TEXT NOT NULL DEFAULT '',
    version        INTEGER NOT NULL DEFAULT 1,
    permissions    TEXT,
    created_at     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_categories_parent ON categories(parent_id);
CREATE TABLE IF NOT EXISTS items (
    id             TEXT PRIMARY KEY,
    parent_id      TEXT NOT NULL,
    name           TEXT NOT NULL,
    asset_id       TEXT NOT NULL,
    asset_type     TEXT NOT NULL,
    inventory_type TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    flags          INTEGER NOT NULL DEFAULT 0,
    sale_type      TEXT NOT NULL DEFAULT 'not',
    sale_price     INTEGER NOT NULL DEFAULT 0,
    permissions    TEXT,
    created_at     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_items_parent ON items(parent_id);
CREATE TABLE IF NOT EXISTS worn (
    item_id TEXT PRIMARY KEY,
    slot    TEXT NOT NULL,
    worn_at INTEGER NOT NULL DEFAULT 0
);
"""


class InventoryStore:
    def __init__(self, data_dir: str, filename: str = DB_FILENAME):
        self.data_dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, filename)
        self._db = open_sqlite(self.path)
        self._db.executescript(_SCHEMA)
        self._db.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        self._db.commit()

    def close(self) -> None:
        try:
            self._db.close()
        except Exception:  # noqa: BLE001 - closing an already-broken handle must not raise
            pass

    # ---- meta ------------------------------------------------------------
    def get_meta(self, key: str) -> Optional[str]:
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self._db.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    # ---- library ---------------------------------------------------------
    def is_seeded(self) -> bool:
        return self.get_meta("seeded") == "1"

    def seed(self, categories: Iterable[Category], items: Iterable[Item], worn: Dict[str, str], now: int) -> None:
        with self._db:
            self._db.execute("DELETE FROM categories")
            self._db.execute("DELETE FROM items")
            self._db.execute("DELETE FROM worn")
            self._db.executemany(
                "INSERT INTO categories(id, parent_id, name, folder_type, preferred_type, description, version, permissions, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    (
                        c.id, c.parent_id, c.name, c.folder_type, c.preferred_type, c.description,
                        c.version, self._encode_perms(c.permissions), c.created_at,
                    )
                    for c in categories
                ],
            )
            self._db.executemany(
                "INSERT INTO items(id, parent_id, name, asset_id, asset_type, inventory_type, description, flags,"
                " sale_type, sale_price, permissions, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        i.id, i.parent_id, i.name, i.asset_id, i.asset_type, i.inventory_type, i.description,
                        i.flags, i.sale_type, i.sale_price, self._encode_perms(i.permissions), i.created_at,
                    )
                    for i in items
                ],
            )
            self._db.executemany(
                "INSERT INTO worn(item_id, slot, worn_at) VALUES(?,?,?)",
                [(item_id, slot, now) for item_id, slot in worn.items()],
            )
            self.set_meta("seeded", "1")
            self.set_meta("seeded_at", str(now))

    def load_categories(self) -> List[Category]:
        rows = self._db.execute("SELECT * FROM categories ORDER BY created_at, id").fetchall()
        return [
            Category(
                id=r["id"], parent_id=r["parent_id"], name=r["name"], folder_type=r["folder_type"],
                preferred_type=r["preferred_type"], description=r["description"], version=r["version"],
                permissions=self._decode_perms(r["permissions"]), created_at=r["created_at"],
            )
            for r in rows
        ]

    def load_items(self) -> List[Item]:
        rows = self._db.execute("SELECT * FROM items ORDER BY created_at, id").fetchall()
        return [
            Item(
                id=r["id"], parent_id=r["parent_id"], name=r["name"], asset_id=r["asset_id"],
                asset_type=r["asset_type"], inventory_type=r["inventory_type"], description=r["description"],
                flags=r["flags"], sale_type=r["sale_type"], sale_price=r["sale_price"],
                permissions=self._decode_perms(r["permissions"]), created_at=r["created_at"],
            )
            for r in rows
        ]

    def load_worn(self) -> Dict[str, int]:
        rows = self._db.execute("SELECT item_id, worn_at FROM worn").fetchall()
        return {r["item_id"]: r["worn_at"] for r in rows}

    def load_slots(self) -> Dict[str, str]:
        rows = self._db.execute("SELECT item_id, slot FROM worn ORDER BY slot").fetchall()
        return {r["item_id"]: r["slot"] for r in rows}

    # ---- mutations (used by receive_item: Direct Delivery into Received Items) ----
    def insert_category(self, c: Category) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO categories(id, parent_id, name, folder_type, preferred_type, description, version, permissions, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (c.id, c.parent_id, c.name, c.folder_type, c.preferred_type, c.description,
                 c.version, self._encode_perms(c.permissions), c.created_at),
            )

    def insert_item(self, i: Item) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO items(id, parent_id, name, asset_id, asset_type, inventory_type, description, flags,"
                " sale_type, sale_price, permissions, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (i.id, i.parent_id, i.name, i.asset_id, i.asset_type, i.inventory_type, i.description,
                 i.flags, i.sale_type, i.sale_price, self._encode_perms(i.permissions), i.created_at),
            )

    # ---- codecs ----------------------------------------------------------
    @staticmethod
    def _encode_perms(perms: Optional[Permissions]) -> Optional[str]:
        if perms is None:
            return None
        doc = perms.to_dict()
        # persist only the raw fields; derived rights are recomputed on load
        return json.dumps({
            "creator": doc["creator"], "owner": doc["owner"], "lastOwner": doc["lastOwner"],
            "group": doc["group"], "isGroupOwned": doc["isGroupOwned"], "masks": doc["masks"],
        })

    @staticmethod
    def _decode_perms(raw: Optional[str]) -> Optional[Permissions]:
        if not raw:
            return None
        return Permissions.from_dict(json.loads(raw))