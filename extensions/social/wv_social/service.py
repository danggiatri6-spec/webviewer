"""SocialService — friends / groups / IM session queries on top of SocialStore."""
from __future__ import annotations

import os
import threading
import time
from typing import Dict, List, Optional

from wv_ext import bad_request, not_found

from .model import Friend, Group, IMSession
from .seed import default_social
from .store import SocialStore

EXT_ID = "social"


def default_data_dir(ext_id: str = EXT_ID) -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "webviewer", "ext-data", ext_id)


class SocialService:
    def __init__(self, data_dir: Optional[str] = None, auto_seed: bool = True, clock=time.time):
        self.data_dir = data_dir or default_data_dir()
        self._clock = clock
        self._lock = threading.RLock()
        self.store = SocialStore(self.data_dir)
        if auto_seed and not self.store.is_seeded():
            friends, groups, ims = default_social()
            self.store.seed(friends, groups, ims, int(self._clock()))

    def close(self) -> None:
        with self._lock:
            self.store.close()

    # ---- summary ---------------------------------------------------------
    def stats(self) -> Dict[str, int]:
        with self._lock:
            friends = self.store.load_friends()
            groups = self.store.load_groups()
            ims = self.store.load_ims()
        return {
            "friends": len(friends),
            "online": sum(1 for f in friends if f.online),
            "groups": len(groups),
            "ims": len(ims),
            "unread": sum(m.unread for m in ims),
        }

    def summary_text(self) -> str:
        s = self.stats()
        return f"{s['friends']} 位好友（{s['online']} 在线）· {s['groups']} 个群"

    def summary(self) -> dict:
        s = self.stats()
        return {
            "id": EXT_ID,
            "friends": s["friends"],
            "online": s["online"],
            "groups": s["groups"],
            "ims": s["ims"],
            "unread": s["unread"],
            "text": self.summary_text(),
        }

    # ---- friends ---------------------------------------------------------
    def friends(self, online: Optional[bool] = None, q: Optional[str] = None) -> dict:
        with self._lock:
            rows = self.store.load_friends()
        if online is True:
            rows = [f for f in rows if f.online]
        elif online is False:
            rows = [f for f in rows if not f.online]
        needle = (q or "").strip().casefold()
        if needle:
            rows = [
                f for f in rows
                if needle in f.name.casefold() or needle in f.username.casefold() or needle in f.status.casefold()
            ]
        rows.sort(key=lambda f: (not f.online, f.name.casefold()))
        # `friends` keeps the legacy field name used by the 0.1.x sidecar.
        return {"total": len(rows), "online": sum(1 for f in rows if f.online), "friends": [f.to_dict() for f in rows]}

    def friend(self, friend_id: str) -> dict:
        with self._lock:
            rows = self.store.load_friends()
            ims = self.store.load_ims()
        hit = next((f for f in rows if f.id == friend_id), None)
        if hit is None:
            raise not_found("unknown_friend", f"unknown friend: {friend_id}")
        out = hit.to_dict()
        out["sessions"] = [m.id for m in ims if m.peer_id == hit.id]
        return out

    # ---- groups ----------------------------------------------------------
    def groups(self, q: Optional[str] = None) -> dict:
        with self._lock:
            rows = self.store.load_groups()
        needle = (q or "").strip().casefold()
        if needle:
            rows = [g for g in rows if needle in g.name.casefold() or needle in g.charter.casefold()]
        out = [g.to_dict() for g in rows]
        return {"total": len(out), "groups": out}

    def group(self, group_id: str) -> dict:
        with self._lock:
            rows = self.store.load_groups()
            ims = self.store.load_ims()
        hit = next((g for g in rows if g.id == group_id), None)
        if hit is None:
            raise not_found("unknown_group", f"unknown group: {group_id}")
        out = hit.to_dict()
        out["sessions"] = [m.id for m in ims if m.peer_id == hit.id and m.kind == "group"]
        return out

    # ---- IM sessions -----------------------------------------------------
    def ims(self, kind: Optional[str] = None, unread: Optional[bool] = None) -> dict:
        with self._lock:
            rows = self.store.load_ims()
        if kind:
            rows = [m for m in rows if m.kind == kind]
        if unread is True:
            rows = [m for m in rows if m.unread > 0]
        elif unread is False:
            rows = [m for m in rows if m.unread == 0]
        out = [m.to_dict() for m in rows]
        return {"total": len(out), "unread": sum(m.unread for m in rows), "sessions": out}

    def im(self, session_id: str) -> dict:
        with self._lock:
            rows = self.store.load_ims()
        hit = next((m for m in rows if m.id == session_id), None)
        if hit is None:
            raise not_found("unknown_session", f"unknown session: {session_id}")
        return hit.to_dict()