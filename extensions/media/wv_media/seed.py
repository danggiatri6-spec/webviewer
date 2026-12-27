"""Default media directory: 3 streams + one active playback on stream 1."""
from __future__ import annotations

from typing import List, Tuple

from .model import MediaStream, PlaybackState

STREAM_IDS = [
    "51000000-0000-4000-8000-000000000001",
    "51000000-0000-4000-8000-000000000002",
    "51000000-0000-4000-8000-000000000003",
]


def default_streams() -> List[MediaStream]:
    return [
        MediaStream(
            id=STREAM_IDS[0], title="潮声电台 · Lo-fi", parcel="Coastal Demo",
            url="https://stream.example.invalid/coastal-lofi", genre="Lo-fi",
            kind="parcel_audio", volume=0.6, controls="mini", auto_play=True, auto_loop=True,
        ),
        MediaStream(
            id=STREAM_IDS[1], title="SL 经典舞曲", parcel="登记处广场",
            url="https://stream.example.invalid/plaza-dance", genre="Dance",
            kind="parcel_audio", volume=0.4, controls="mini", auto_play=False, auto_loop=True,
        ),
        MediaStream(
            id=STREAM_IDS[2], title="木吉他指弹", parcel="创作者市集",
            url="https://stream.example.invalid/market-guitar", genre="Acoustic",
            kind="media_on_prim", volume=0.5, controls="standard", auto_play=False, auto_loop=False,
            home_url="https://stream.example.invalid/market-guitar-home", width=512, height=512,
        ),
    ]


def default_playback(now: int) -> PlaybackState:
    """Stream 1 is already 42 seconds into playback when the library is seeded."""
    return PlaybackState(stream_id=STREAM_IDS[0], playing=True, elapsed_base=0,
                         started_at=int(now) - 42, muted=False, volume=0.6)


def default_media(now: int) -> Tuple[List[MediaStream], PlaybackState]:
    return default_streams(), default_playback(now)