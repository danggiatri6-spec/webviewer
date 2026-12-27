"""Media value objects: MediaStream (stream directory entry) and PlaybackState."""
from __future__ import annotations

import re
from dataclasses import dataclass

URL_MAX = 1024
TITLE_MAX = 127
PARCEL_MAX = 127
GENRE_MAX = 63
KINDS = ("parcel_audio", "media_on_prim")
CONTROLS = ("standard", "mini")  # LLMediaEntry::MediaControls { STANDARD = 0, MINI = 1 }

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_URL_RE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)


class ValidationError(ValueError):
    pass


def _text(value: str, name: str, limit: int, allow_empty: bool) -> None:
    if not isinstance(value, str):
        raise ValidationError(f"{name} must be a string")
    if not allow_empty and not value.strip():
        raise ValidationError(f"{name} must not be empty")
    if len(value.encode("utf-8")) > limit:
        raise ValidationError(f"{name} exceeds {limit} bytes")


def _url(value: str, name: str, allow_empty: bool) -> None:
    if value == "" and allow_empty:
        return
    if not isinstance(value, str) or len(value) > URL_MAX or not _URL_RE.match(value):
        raise ValidationError(f"{name} must be an http(s) URL")


@dataclass
class MediaStream:
    """One playable stream: parcel music URL or a media-on-a-prim entry."""

    id: str
    title: str
    parcel: str
    url: str                        # current / streaming URL
    genre: str = ""
    kind: str = "parcel_audio"      # parcel_audio (LLParcel::mMusicURL) | media_on_prim (LLMediaEntry)
    volume: float = 0.5             # 0..1, maps to LLAudioEngine gain (mMasterGain / stream gain)
    controls: str = "standard"      # LLMediaEntry::MediaControls
    auto_play: bool = False
    auto_loop: bool = True
    auto_scale: bool = False
    auto_zoom: bool = False
    home_url: str = ""              # LLMediaEntry::home URL
    width: int = 0                  # media texture size for media_on_prim
    height: int = 0

    def validate(self) -> None:
        if not _UUID_RE.match(self.id or ""):
            raise ValidationError("stream.id must be a UUID")
        _text(self.title, "stream.title", TITLE_MAX, allow_empty=False)
        _text(self.parcel, "stream.parcel", PARCEL_MAX, allow_empty=False)
        _text(self.genre, "stream.genre", GENRE_MAX, allow_empty=True)
        if self.kind not in KINDS:
            raise ValidationError(f"stream.kind must be one of {KINDS}")
        _url(self.url, "stream.url", allow_empty=False)
        _url(self.home_url, "stream.homeUrl", allow_empty=True)
        if not isinstance(self.volume, (int, float)) or isinstance(self.volume, bool) or not (0.0 <= float(self.volume) <= 1.0):
            raise ValidationError("stream.volume must be within [0, 1]")
        if self.controls not in CONTROLS:
            raise ValidationError(f"stream.controls must be one of {CONTROLS}")
        for name in ("width", "height"):
            v = getattr(self, name)
            if not isinstance(v, int) or isinstance(v, bool) or v < 0 or v > 4096:
                raise ValidationError(f"stream.{name} out of range")

    def to_dict(self) -> dict:
        doc = {
            "id": self.id,
            "title": self.title,
            "parcel": self.parcel,
            "url": self.url,
            "genre": self.genre,
            "kind": self.kind,
            "volume": self.volume,
            "controls": self.controls,
            "autoPlay": self.auto_play,
            "autoLoop": self.auto_loop,
        }
        if self.kind == "media_on_prim":
            doc.update({
                "homeUrl": self.home_url,
                "autoScale": self.auto_scale,
                "autoZoom": self.auto_zoom,
                "width": self.width,
                "height": self.height,
            })
        return doc


@dataclass
class PlaybackState:
    """Single active playback (LLStreamingAudio is one stream at a time)."""

    stream_id: str
    playing: bool = False
    elapsed_base: int = 0   # seconds accumulated before the current play window
    started_at: int = 0     # epoch seconds when playback (re)started; 0 if paused/stopped
    muted: bool = False
    volume: float = 0.6     # master volume applied on top of the stream volume

    def elapsed(self, now: int) -> int:
        if self.playing and self.started_at > 0:
            return self.elapsed_base + max(0, int(now) - self.started_at)
        return self.elapsed_base

    def to_dict(self, now: int) -> dict:
        return {
            "streamId": self.stream_id,
            "playing": self.playing,
            "elapsedSec": self.elapsed(now),
            "muted": self.muted,
            "volume": self.volume,
        }