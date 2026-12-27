"""SQLite persistence for the ai-copilot extension (copilot.sqlite3).

Only the copilot's own audit log lives here (input digest + result JSON); it
never stores or mutates SL world/account/wallet/inventory state.
"""
from __future__ import annotations

import json
import os
from typing import Optional

from wv_ext import open_sqlite

SCHEMA_VERSION = 1
DB_FILENAME = "copilot.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    digest TEXT NOT NULL,
    input_count INTEGER NOT NULL,
    result_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_analyses_created ON analyses(created_at, id);
"""


class CopilotStore:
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

    def save_analysis(self, kind: str, created_at: int, digest: str, input_count: int, result: dict) -> int:
        with self._db:
            cur = self._db.execute(
                "INSERT INTO analyses(kind, created_at, digest, input_count, result_json) VALUES(?,?,?,?,?)",
                (kind, int(created_at), digest, int(input_count), json.dumps(result, ensure_ascii=False, sort_keys=True)),
            )
        return int(cur.lastrowid)

    def count_analyses(self) -> int:
        row = self._db.execute("SELECT COUNT(*) AS n FROM analyses").fetchone()
        return int(row["n"]) if row else 0

    def last_kind(self) -> str:
        row = self._db.execute("SELECT kind FROM analyses ORDER BY id DESC LIMIT 1").fetchone()
        return row["kind"] if row else ""

    def recent(self, limit: int = 20) -> list[dict]:
        rows = self._db.execute(
            "SELECT id, kind, created_at, digest, input_count, result_json FROM analyses ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        out = []
        for r in rows:
            try:
                result = json.loads(r["result_json"])
            except Exception:  # noqa: BLE001
                result = {}
            summary = result.get("summary") or result.get("summaryText") or ""
            out.append({
                "analysisId": int(r["id"]), "kind": r["kind"], "createdAt": int(r["created_at"]),
                "digest": r["digest"], "inputCount": int(r["input_count"]),
                "summary": summary,
                "suggestionCount": len(result.get("suggestions") or []),
            })
        return out
