"""Second Life GetTexture CAPS fetcher & J2K -> WebP mobile transcoder.

Implements the Host-side texture pipeline:
  - Priority tier sizing & WebP quality caps:
      P0: 512px (q=82), P1: 512px (q=80), P2: 512px (q=75),
      P3: 256px (q=68), P4: 128px (q=60), thumb: 64px (q=55)
  - Concurrency semaphore: max(1, os.cpu_count() // 2) so transcoding never
    starves the 30 Hz movement / chat loop.
  - Disk + LRU memory cache keyed by `<uuid>_<max_dim>.webp`.
  - CAPS GetTexture URLs stay strictly inside gateway memory and are never
    exposed to the browser.
"""
from __future__ import annotations

import io
import os
import re
import threading
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Callable

try:
    from PIL import Image, features as pil_features
    HAS_PIL = True
    HAS_WEBP = bool(pil_features.check("webp"))
    HAS_J2K = bool(pil_features.check("jpg_2000"))
except Exception:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    HAS_PIL = False
    HAS_WEBP = False
    HAS_J2K = False

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

TIER_SPECS: dict[str, tuple[int, int]] = {
    "P0": (512, 82),
    "P1": (512, 80),
    "P2": (512, 75),
    "P3": (256, 68),
    "P4": (128, 60),
    "thumb": (64, 55),
}

MAX_RAW_TEXTURE_BYTES = 8 * 1024 * 1024  # 8 MB cap on single SL J2K asset


class SlTextureError(RuntimeError):
    pass


def validate_texture_id(texture_id: str) -> str:
    clean = (texture_id or "").strip().lower()
    if not UUID_RE.match(clean):
        raise ValueError("invalid_texture_id")
    return clean


def tier_spec(tier: str | None) -> tuple[str, int, int]:
    key = (tier or "P2").strip()
    if key not in TIER_SPECS:
        key = "P2"
    dim, qual = TIER_SPECS[key]
    return key, dim, qual


def transcode_to_webp(raw_bytes: bytes, *, max_dim: int = 512, quality: int = 75) -> bytes:
    """Decode JPEG2000 (or PNG/JPEG) bytes and encode a downscaled WebP image."""
    if not HAS_PIL or Image is None or not HAS_WEBP:
        raise SlTextureError("pillow_webp_unavailable")
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            w, h = img.size
            if max(w, h) > max_dim:
                img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="WEBP", quality=int(quality), method=4)
            return out.getvalue()
    except Exception as exc:
        raise SlTextureError(f"transcode_failed: {type(exc).__name__}") from exc


def _default_http_get(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "image/x-j2c, image/jp2, */*",
            "User-Agent": "WebViewerSLGateway/0.1",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(MAX_RAW_TEXTURE_BYTES + 1)
        if len(data) > MAX_RAW_TEXTURE_BYTES:
            raise SlTextureError("texture_too_large")
        return data


class SlTexturePipeline:
    """Thread-safe GetTexture CAPS fetcher + J2K->WebP transcoder with LRU & disk cache."""

    def __init__(
        self,
        *,
        cache_dir: str | Path | None = None,
        mem_entries: int = 128,
        http_get: Callable[[str, float], bytes] | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir is not None:
            (self.cache_dir / "tex").mkdir(parents=True, exist_ok=True)
        self.mem_entries = max(8, int(mem_entries))
        self.http_get = http_get or _default_http_get
        self.timeout = float(timeout)
        self._lock = threading.Lock()
        self._mem: OrderedDict[str, bytes] = OrderedDict()
        cores = os.cpu_count() or 2
        self._transcode_sem = threading.Semaphore(max(1, cores // 2))
        self.hits = 0
        self.misses = 0

    def _cache_key(self, tex_id: str, max_dim: int) -> str:
        return f"{tex_id}_{max_dim}.webp"

    def _disk_path(self, key: str) -> Path | None:
        if self.cache_dir is None:
            return None
        return self.cache_dir / "tex" / key

    def _get_cached(self, key: str) -> bytes | None:
        with self._lock:
            val = self._mem.get(key)
            if val is not None:
                self._mem.move_to_end(key)
                self.hits += 1
                return val
        dp = self._disk_path(key)
        if dp is not None and dp.is_file():
            data = dp.read_bytes()
            self._put_mem(key, data)
            with self._lock:
                self.hits += 1
            return data
        return None

    def _put_mem(self, key: str, data: bytes) -> None:
        with self._lock:
            self._mem[key] = data
            self._mem.move_to_end(key)
            while len(self._mem) > self.mem_entries:
                self._mem.popitem(last=False)

    def fetch_webp(self, caps_url: str, texture_id: str, *, tier: str = "P2") -> tuple[bytes, dict[str, str]]:
        """Fetch texture from SL GetTexture CAPS URL and transcode to WebP."""
        tex_id = validate_texture_id(texture_id)
        t_name, max_dim, quality = tier_spec(tier)
        key = self._cache_key(tex_id, max_dim)

        cached = self._get_cached(key)
        if cached is not None:
            return cached, {"X-SL-Texture-Cache": "hit", "X-SL-Texture-Tier": t_name}

        if not caps_url:
            raise SlTextureError("get_texture_cap_missing")
        sep = "&" if "?" in caps_url else "?"
        url = f"{caps_url}{sep}texture_id={tex_id}"

        with self._lock:
            self.misses += 1

        raw = self.http_get(url, self.timeout)
        with self._transcode_sem:
            webp = transcode_to_webp(raw, max_dim=max_dim, quality=quality)

        self._put_mem(key, webp)
        dp = self._disk_path(key)
        if dp is not None:
            try:
                tmp = dp.with_suffix(".webp.tmp")
                tmp.write_bytes(webp)
                tmp.replace(dp)
            except OSError:
                pass
        return webp, {"X-SL-Texture-Cache": "miss", "X-SL-Texture-Tier": t_name}

    def stats(self) -> dict[str, int | bool]:
        with self._lock:
            return {
                "hits": self.hits,
                "misses": self.misses,
                "cachedMem": len(self._mem),
                "j2kSupported": HAS_J2K,
                "webpSupported": HAS_WEBP,
            }
