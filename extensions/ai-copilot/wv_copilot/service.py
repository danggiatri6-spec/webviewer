"""CopilotService — read-only chat summary + interaction recommendation.

The service is deliberately compute-only with respect to SL: it has no host
client, no wallet/inventory access and never returns an executable command. Its
only write is an append-only local audit row in its isolated SQLite database.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from typing import Optional

from wv_ext import ApiError, bad_request

from .model import ValidationError, analyze_chat, rank_interactions
from .store import CopilotStore

EXT_ID = "ai-copilot"


def default_data_dir(ext_id: str = EXT_ID) -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "webviewer", "ext-data", ext_id)


def _digest(doc) -> str:
    raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


class CopilotService:
    def __init__(self, data_dir: Optional[str] = None, clock=time.time):
        self.data_dir = data_dir or default_data_dir()
        self._clock = clock
        self._lock = threading.RLock()
        self.store = CopilotStore(self.data_dir)

    def close(self) -> None:
        with self._lock:
            self.store.close()

    # ---- summary ---------------------------------------------------------
    def stats(self) -> dict:
        with self._lock:
            return {"analyses": self.store.count_analyses(), "lastKind": self.store.last_kind()}

    def summary_text(self) -> str:
        s = self.stats()
        return f"只读副驾 · 已分析 {s['analyses']} 次 · 不执行任何动作"

    def summary(self) -> dict:
        s = self.stats()
        return {"id": EXT_ID, "readOnly": True, "analyses": s["analyses"], "lastKind": s["lastKind"],
                "text": self.summary_text()}

    # ---- capabilities ----------------------------------------------------
    def capabilities(self) -> dict:
        return {
            "id": EXT_ID,
            "readOnly": True,
            "writesWorld": False,
            "writesWallet": False,
            "writesInventory": False,
            "executesActions": False,
            "callsLLM": False,
            "networkCalls": False,
            "engine": "local-rules-v1",
            "features": ["summarize_chat", "recommend_interactions"],
            "endpoints": ["GET /capabilities", "POST /copilot/summarize", "POST /copilot/recommend", "GET /copilot/history"],
            "note": "离线规则引擎；只做摘要与建议，从不向 Host/世界/钱包/库存发送指令（后续 suggest-action 必须经用户确认，不在本版本）",
        }

    # ---- chat summary ----------------------------------------------------
    def summarize(self, payload) -> dict:
        if not isinstance(payload, dict):
            raise bad_request("bad_json", "request body must be a JSON object")
        max_points = payload.get("maxPoints", 3)
        if isinstance(max_points, bool) or not isinstance(max_points, int):
            max_points = 3
        try:
            result = analyze_chat(payload.get("messages"), max_points=max_points)
            msgs = payload.get("messages") if isinstance(payload.get("messages"), list) else []
            digest = _digest({"messages": msgs[-60:]})
        except ValidationError as err:
            raise bad_request("bad_request", str(err))
        with self._lock:
            analysis_id = self.store.save_analysis(result["kind"], int(self._clock()), digest,
                                                   result["messageCount"], result)
        result.update({"ok": True, "readOnly": True, "executesActions": False, "analysisId": analysis_id,
                       "digest": digest})
        return result

    # ---- interaction recommendation -------------------------------------
    def recommend(self, payload) -> dict:
        if not isinstance(payload, dict):
            raise bad_request("bad_json", "request body must be a JSON object")
        limit = payload.get("limit", 5)
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = 5
        intent = payload.get("intent") if isinstance(payload.get("intent"), str) else ""
        try:
            result = rank_interactions(payload.get("player"), payload.get("interactions"), intent=intent, limit=limit, sl_world=payload.get("slWorld"))
            digest = _digest({"player": payload.get("player"), "intent": intent,
                              "interactions": payload.get("interactions") or {}})
        except ValidationError as err:
            raise bad_request("bad_request", str(err))
        with self._lock:
            analysis_id = self.store.save_analysis(result["kind"], int(self._clock()), digest, len(result["suggestions"]), result)
        result.update({"ok": True, "readOnly": True, "executesActions": False, "analysisId": analysis_id,
                       "digest": digest})
        return result

    # ---- history (local audit log) --------------------------------------
    def history(self, limit: int = 20) -> dict:
        with self._lock:
            total = self.store.count_analyses()
            rows = self.store.recent(limit)
        return {"total": total, "analyses": rows}
