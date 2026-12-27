"""SQLite persistence for the media extension (media.sqlite3)."""
from __future__ import annotations

import os
from typing import Iterable, Optional

from wv_ext import open_sqlite

from .model import MediaStream, PlaybackState

SCHEMA_VERSION = 1
DB_FILENAME = "media.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS streams (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, parcel TEXT NOT NULL, url TEXT NOT NULL,
    genre TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'parcel_audio',
    volume REAL NOT NULL DEFAULT 0.5, controls TEXT NOT NULL DEFAULT 'standard',
    auto_play INTEGER NOT NULL DEFAULT 0, auto_loop INTEGER NOT NULL DEFAULT 1,
    auto_scale INTEGER NOT NULL DEFAULT 0, auto_zoom INTEGER NOT NULL DEFAULT 0,
    home_url TEXT NOT NULL DEFAULT '', width INTEGER NOT NULL DEFAULT 0, height INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS playback (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    stream_id TEXT NOT NULL, playing INTEGER NOT NULL DEFAULT 0,
    elapsed_base INTEGER NOT NULL DEFAULT 0, started_at INTEGER NOT NULL DEFAULT 0,
    muted INTEGER NOT NULL DEFAULT 0, volume REAL NOT NULL DEFAULT 0.6
);
"""


class MediaStore:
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

    def seed(self, streams: Iterable[MediaStream], playback: PlaybackState, now: int) -> None:
        with self._db:
            self._db.execute("DELETE FROM streams")
            self._db.execute("DELETE FROM playback")
            self._db.executemany(
                "INSERT INTO streams(id, title, parcel, url, genre, kind, volume, controls, auto_play, auto_loop,"
                " auto_scale, auto_zoom, home_url, width, height) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        s.id, s.title, s.parcel, s.url, s.genre, s.kind, float(s.volume), s.controls,
                        int(s.auto_play), int(s.auto_loop), int(s.auto_scale), int(s.auto_zoom),
                        s.home_url, s.width, s.height,
                    )
                    for s in streams
                ],
            )
            self.save_playback(playback, now)

    def save_playback(self, p: PlaybackState, now: int) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO playback(id, stream_id, playing, elapsed_base, started_at, muted, volume)"
                " VALUES(1,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET stream_id=excluded.stream_id,"
                " playing=excluded.playing, elapsed_base=excluded.elapsed_base, started_at=excluded.started_at,"
                " muted=excluded.muted, volume=excluded.volume",
                (p.stream_id, int(p.playing), p.elapsed_base, p.started_at, int(p.muted), float(p.volume)),
            )
            self._db.execute(
                "INSERT INTO meta(key, value) VALUES('seeded', '1') ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )
            self._db.execute(
                "INSERT INTO meta(key, value) VALUES('seeded_at', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(now),),
            )

    def load_streams(self) -> list:
        rows = self._db.execute("SELECT * FROM streams ORDER BY id").fetchall()
        return [
            MediaStream(
                id=r["id"], title=r["title"], parcel=r["parcel"], url=r["url"], genre=r["genre"],
                kind=r["kind"], volume=r["volume"], controls=r["controls"], auto_play=bool(r["auto_play"]),
                auto_loop=bool(r["auto_loop"]), auto_scale=bool(r["auto_scale"]), auto_zoom=bool(r["auto_zoom"]),
                home_url=r["home_url"], width=r["width"], height=r["height"],
            )
            for r in rows
        ]

    def load_playback(self) -> Optional[PlaybackState]:
        r = self._db.execute("SELECT * FROM playback WHERE id = 1").fetchone()
        if r is None:
            return None
        return PlaybackState(
            stream_id=r["stream_id"], playing=bool(r["playing"]), elapsed_base=r["elapsed_base"],
            started_at=r["started_at"], muted=bool(r["muted"]), volume=r["volume"],
        )