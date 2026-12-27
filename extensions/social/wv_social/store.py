"""SQLite persistence for the social extension (social.sqlite3)."""
from __future__ import annotations

import os
from typing import Iterable, List, Optional

from wv_ext import open_sqlite

from .model import Friend, Group, IMSession

SCHEMA_VERSION = 1
DB_FILENAME = "social.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS friends (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, username TEXT NOT NULL DEFAULT '',
    online INTEGER NOT NULL DEFAULT 0, region TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT '',
    see_online INTEGER NOT NULL DEFAULT 1, see_on_map INTEGER NOT NULL DEFAULT 1,
    modify_objects INTEGER NOT NULL DEFAULT 0, last_seen INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS groups (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, members INTEGER NOT NULL DEFAULT 1,
    role TEXT NOT NULL DEFAULT 'member', open_join INTEGER NOT NULL DEFAULT 0,
    charter TEXT NOT NULL DEFAULT '', fee INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS im_sessions (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, peer_id TEXT NOT NULL,
    unread INTEGER NOT NULL DEFAULT 0, muted INTEGER NOT NULL DEFAULT 0,
    last_sender TEXT NOT NULL DEFAULT '', last_text TEXT NOT NULL DEFAULT '', last_at INTEGER NOT NULL DEFAULT 0
);
"""


class SocialStore:
    def __init__(self, data_dir: str, filename: str = DB_FILENAME):
        self.data_dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, filename)
        self._db = open_sqlite(self.path)
        self._db.executescript(_SCHEMA)
        self._db.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
        self._db.commit()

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

    def seed(self, friends: Iterable[Friend], groups: Iterable[Group], ims: Iterable[IMSession], now: int) -> None:
        with self._db:
            self._db.execute("DELETE FROM friends")
            self._db.execute("DELETE FROM groups")
            self._db.execute("DELETE FROM im_sessions")
            self._db.executemany(
                "INSERT INTO friends(id, name, username, online, region, status, see_online, see_on_map, modify_objects, last_seen)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                [
                    (f.id, f.name, f.username, int(f.online), f.region, f.status,
                     int(f.see_online), int(f.see_on_map), int(f.modify_objects), f.last_seen)
                    for f in friends
                ],
            )
            self._db.executemany(
                "INSERT INTO groups(id, name, members, role, open_join, charter, fee) VALUES(?,?,?,?,?,?,?)",
                [(g.id, g.name, g.members, g.role, int(g.open_join), g.charter, g.fee) for g in groups],
            )
            self._db.executemany(
                "INSERT INTO im_sessions(id, kind, title, peer_id, unread, muted, last_sender, last_text, last_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    (m.id, m.kind, m.title, m.peer_id, m.unread, int(m.muted), m.last_sender, m.last_text, m.last_at)
                    for m in ims
                ],
            )
            self._db.execute(
                "INSERT INTO meta(key, value) VALUES('seeded', '1') ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )
            self._db.execute(
                "INSERT INTO meta(key, value) VALUES('seeded_at', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(now),),
            )

    def load_friends(self) -> List[Friend]:
        rows = self._db.execute("SELECT * FROM friends ORDER BY id").fetchall()
        return [
            Friend(
                id=r["id"], name=r["name"], username=r["username"], online=bool(r["online"]),
                region=r["region"], status=r["status"], see_online=bool(r["see_online"]),
                see_on_map=bool(r["see_on_map"]), modify_objects=bool(r["modify_objects"]),
                last_seen=r["last_seen"],
            )
            for r in rows
        ]

    def load_groups(self) -> List[Group]:
        rows = self._db.execute("SELECT * FROM groups ORDER BY id").fetchall()
        return [
            Group(
                id=r["id"], name=r["name"], members=r["members"], role=r["role"],
                open_join=bool(r["open_join"]), charter=r["charter"], fee=r["fee"],
            )
            for r in rows
        ]

    def load_ims(self) -> List[IMSession]:
        rows = self._db.execute("SELECT * FROM im_sessions ORDER BY last_at DESC, id").fetchall()
        return [
            IMSession(
                id=r["id"], kind=r["kind"], title=r["title"], peer_id=r["peer_id"], unread=r["unread"],
                muted=bool(r["muted"]), last_sender=r["last_sender"], last_text=r["last_text"], last_at=r["last_at"],
            )
            for r in rows
        ]