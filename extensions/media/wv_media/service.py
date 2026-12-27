"""MediaService — stream directory + live playback clock on top of MediaStore."""
from __future__ import annotations

import os
import threading
import time
from typing import Optional

from wv_ext import not_found

from .model import PlaybackState
from .seed import default_media
from .store import MediaStore

EXT_ID = "media"


def default_data_dir(ext_id: str = EXT_ID) -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "webviewer", "ext-data", ext_id)


class MediaService:
    def __init__(self, data_dir: Optional[str] = None, auto_seed: bool = True, clock=time.time):
        self.data_dir = data_dir or default_data_dir()
        self._clock = clock
        self._lock = threading.RLock()
        self.store = MediaStore(self.data_dir)
        if auto_seed and not self.store.is_seeded():
            streams, playback = default_media(int(self._clock()))
            self.store.seed(streams, playback, int(self._clock()))

    def close(self) -> None:
        with self._lock:
            self.store.close()

    def _now(self) -> int:
        return int(self._clock())

    # ---- summary ---------------------------------------------------------
    def stats(self) -> dict:
        with self._lock:
            streams = self.store.load_streams()
            playback = self.store.load_playback()
        by_id = {s.id: s for s in streams}
        return {
            "streams": len(streams),
            "parcelStreams": sum(1 for s in streams if s.kind == "parcel_audio"),
            "mediaEntries": sum(1 for s in streams if s.kind == "media_on_prim"),
            "playing": bool(playback and playback.playing),
            "nowPlaying": by_id[playback.stream_id].title if playback and playback.stream_id in by_id else "",
        }

    def summary_text(self) -> str:
        s = self.stats()
        now = f"正在播放「{s['nowPlaying']}」" if s["playing"] and s["nowPlaying"] else "当前未播放"
        return f"{s['streams']} 条媒体流 · {now}"

    def summary(self) -> dict:
        s = self.stats()
        return {
            "id": EXT_ID,
            "streams": s["streams"],
            "parcelStreams": s["parcelStreams"],
            "mediaEntries": s["mediaEntries"],
            "playing": s["playing"],
            "nowPlaying": s["nowPlaying"],
            "text": self.summary_text(),
        }

    # ---- streams ---------------------------------------------------------
    def streams(self, kind: Optional[str] = None, parcel: Optional[str] = None, q: Optional[str] = None) -> dict:
        with self._lock:
            rows = self.store.load_streams()
            playback = self.store.load_playback()
        if kind:
            rows = [s for s in rows if s.kind == kind]
        if parcel:
            needle_p = parcel.strip().casefold()
            rows = [s for s in rows if s.parcel.casefold() == needle_p]
        needle = (q or "").strip().casefold()
        if needle:
            rows = [
                s for s in rows
                if needle in s.title.casefold() or needle in s.genre.casefold() or needle in s.parcel.casefold()
            ]
        active = playback.stream_id if playback else None
        out = []
        for s in rows:
            doc = s.to_dict()
            doc["active"] = s.id == active
            out.append(doc)
        return {"total": len(out), "streams": out}

    def stream(self, stream_id: str) -> dict:
        with self._lock:
            rows = self.store.load_streams()
            playback = self.store.load_playback()
        hit = next((s for s in rows if s.id == stream_id), None)
        if hit is None:
            raise not_found("unknown_stream", f"unknown stream: {stream_id}")
        doc = hit.to_dict()
        doc["active"] = bool(playback and playback.stream_id == hit.id)
        doc["playing"] = bool(doc["active"] and playback.playing)
        if doc["active"]:
            doc["elapsedSec"] = playback.elapsed(self._now())
        return doc

    # ---- playback --------------------------------------------------------
    def playback(self) -> dict:
        with self._lock:
            streams = self.store.load_streams()
            state = self.store.load_playback()
        if state is None:
            return {"streamId": "", "title": "", "playing": False, "elapsedSec": 0, "muted": False, "volume": 0.0}
        hit = next((s for s in streams if s.id == state.stream_id), None)
        now = self._now()
        doc = state.to_dict(now)
        doc["title"] = hit.title if hit else ""
        doc["stream"] = hit.to_dict() if hit else None
        doc["elapsedSec"] = state.elapsed(now)
        return doc