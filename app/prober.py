"""Background per-platform health prober.

A daemon thread resolves one real, public URL per platform on a schedule and
caches the result, so `GET /health` reports live per-platform status without
doing extraction work in the request path (and so a platform break is visible
on health before a buyer notices). Cheap probing: one URL per platform per
interval, well under any platform rate limit.
"""
from __future__ import annotations

import json
import os
import threading
import time

from . import extractors
from .ssrf import validate_target

PROBE_INTERVAL_S = int(os.environ.get("PROBE_INTERVAL_S", "900"))  # 15 min

# Canonical, public, long-lived URLs. Configurable via PROBE_URLS (JSON map
# platform -> url). These are deliberately innocuous public posts. If a probe
# fails the platform is reported degraded, which is the point of the probe.
DEFAULT_PROBE_URLS = {
    "youtube": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "tiktok": "https://www.tiktok.com/@tiktok/video/6807491984882765062",
    "instagram": "https://www.instagram.com/p/C8l7JRjR5YF/",
    "x": "https://x.com/nasa/status/1889832560500134106",
    "facebook": "https://www.facebook.com/facebook/videos/10155104142387357/",
}

PLATFORMS = ["youtube", "tiktok", "instagram", "x", "facebook"]


class Prober:
    def __init__(self):
        self._urls = self._load_urls()
        self._lock = threading.Lock()
        self._state: dict[str, dict] = {p: _seed(p) for p in PLATFORMS}
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _load_urls(self) -> dict[str, str]:
        raw = os.environ.get("PROBE_URLS")
        if raw:
            try:
                merged = {**DEFAULT_PROBE_URLS, **json.loads(raw)}
                return merged
            except (json.JSONDecodeError, TypeError):
                pass
        return dict(DEFAULT_PROBE_URLS)

    def start(self):
        self._thread.start()

    def _loop(self):
        while True:
            for platform in PLATFORMS:
                try:
                    self._probe(platform)
                except Exception as e:  # never let one platform kill the probe loop
                    self._set(platform, {
                        "status": "error", "source": None, "last_ok": None,
                        "reason": f"probe crashed: {type(e).__name__}: {e}",
                    })
            time.sleep(PROBE_INTERVAL_S)

    def _probe(self, platform: str):
        url = self._urls.get(platform)
        if not url:
            self._set(platform, {"status": "error", "source": None, "last_ok": None, "reason": "No probe URL configured."})
            return
        try:
            _final, plat = validate_target(url)
            assert plat == platform, f"probe url platform mismatch: {plat} != {platform}"
        except Exception as e:
            self._set(platform, {"status": "error", "source": None, "last_ok": None, "reason": f"bad probe URL: {e}"})
            return
        # Probe as a caller would: yt-dlp -> gallery-dl -> oEmbed, but catch the
        # extractor's own fallback so we report the best source that worked.
        result = None
        reason = None
        try:
            result = extractors.resolve(url, platform)
        except extractors.ExtractError as e:
            reason = e.reason
        except Exception as e:
            reason = f"{type(e).__name__}: {e}"
        if result is not None:
            self._set(platform, {
                "status": "ok",
                "source": result.get("extractor"),
                "last_ok": time.time(),
                "reason": None,
                "media_count": len(result.get("media") or []),
            })
        else:
            self._set(platform, {
                "status": "error",
                "source": None,
                "last_ok": None,
                "reason": reason,
            })

    def _set(self, platform: str, value: dict):
        with self._lock:
            self._state[platform] = value

    def snapshot(self) -> dict:
        with self._lock:
            return {p: dict(self._state[p]) for p in PLATFORMS}


def _seed(platform: str) -> dict:
    return {"status": "unknown", "source": None, "last_ok": None, "reason": "Not probed yet."}


_prober: Prober | None = None


def get_prober() -> Prober:
    global _prober
    if _prober is None:
        _prober = Prober()
    return _prober
