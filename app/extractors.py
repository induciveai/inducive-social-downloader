"""Per-platform extraction with fallback.

Chain per platform:
  1. yt-dlp (primary) — all 5 platforms, returns full media URLs + metadata.
  2. gallery-dl (secondary) — Instagram / X (Twitter) / TikTok.
  3. oEmbed (metadata/thumbnail fallback) — YouTube / TikTok / Facebook.

We resolve a URL and return metadata + media URLs only. We never proxy,
re-host or store the media files; callers download directly from the platform
CDN. All extractors run as subprocesses with a hard timeout and an output size
cap, so a stuck or runaway extractor cannot wedge the service.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
from datetime import datetime
from typing import Callable

# Hard caps.
EXTRACT_TIMEOUT_S = int(os.environ.get("EXTRACT_TIMEOUT_S", "20"))
MAX_OUTPUT_BYTES = int(os.environ.get("MAX_OUTPUT_BYTES", str(2 * 1024 * 1024)))  # 2 MB JSON cap

YDL_BIN = os.environ.get("YDL_BIN", "yt-dlp")
GDL_BIN = os.environ.get("GDL_BIN", "gallery-dl")
YOUTUBE_CLIENTS_WITH_A_COMBINED_FILE = "youtube:player_client=default,android"

# Platforms gallery-dl can help with (secondary source).
GALLERY_DL_PLATFORMS = {"instagram", "x"}

# oEmbed endpoints for the metadata-only fallback.
# TikTok removed from v1: geoblocked from inducive-1's India egress.
OEMBED_ENDPOINTS = {
    "youtube": "https://www.youtube.com/oembed?format=json&url={url}",
    "facebook": "https://www.facebook.com/plugins/post/oembed.json/?url={url}",
}


class ExtractError(Exception):
    def __init__(self, reason: str, *, status: int = 424):
        super().__init__(reason)
        self.reason = reason
        self.status = status


def _kill_proc_group(proc) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass
    try:
        proc.kill()
    except Exception:
        pass


def _run(args: list[str], timeout: int) -> str:
    """Run a subprocess, cap its stdout, hard-kill on timeout, raise ExtractError on failure."""
    try:
        proc = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
    except FileNotFoundError:
        raise ExtractError("Extractor binary not found.", status=500)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_proc_group(proc)
        raise ExtractError("Extractor timed out.", status=504)
    if proc.returncode != 0:
        raise ExtractError(_reason_from_stderr(err))
    if len(out) > MAX_OUTPUT_BYTES:
        raise ExtractError("Extractor output too large.", status=413)
    return out.decode("utf-8", "replace")


def _reason_from_stderr(stderr: bytes) -> str:
    text = (stderr or b"").decode("utf-8", "replace")
    # Map yt-dlp's known error strings to honest reasons.
    low = text.lower()
    if "private video" in low or "video is private" in low:
        return "Video is private."
    if "removed" in low or "deleted" in low:
        return "Video has been removed or deleted."
    if "not available in your country" in low or "region" in low and "blocked" in low:
        return "Not available in this region."
    if "unable to download" in low or "unsupported url" in low:
        return "Unsupported URL for this extractor."
    if "members-only" in low or "premium" in low:
        return "Content requires login or a paid account."
    if "sign in" in low or "login" in low:
        return "Requires authentication (not supported)."
    # Last line of stderr is usually the human-readable error.
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if lines:
        return f"Extractor failed: {lines[-1][:200]}"
    return "Extractor failed."


def _has_stream(ext: str | None) -> bool:
    return (ext or "none") != "none"


def _streams(f: dict) -> tuple[bool, bool]:
    vcodec = f.get("vcodec")
    acodec = f.get("acodec")
    has_video = vcodec != "none" if vcodec else _has_stream(f.get("video_ext"))
    if acodec:
        return has_video, acodec != "none"
    unnamed_muxed_file = not vcodec and has_video and "/tweet_video/" not in f["url"]
    return has_video, _has_stream(f.get("audio_ext")) or unnamed_muxed_file


def _normalize_ytdlp_info(info: dict, platform: str, url: str) -> dict:
    """Turn a yt-dlp info dict into our normalized response."""
    def pick(*keys):
        for k in keys:
            v = info.get(k)
            if v is not None and v != "":
                return v
        return None

    formats = info.get("formats") or []
    media = []
    seen = set()
    for f in formats:
        if not isinstance(f, dict):
            continue
        u = f.get("url")
        if not u:
            continue
        # Skip non-media metadata formats (storyboards, sprites) and formats
        # that carry neither audio nor video.
        if (f.get("ext") or "") == "mhtml":
            continue
        note = (f.get("format_note") or "").lower()
        if "storyboard" in note or "default" == note and not f.get("height"):
            continue
        has_video, has_audio = _streams(f)
        if not has_video and not has_audio:
            continue
        key = u
        if key in seen:
            continue
        seen.add(key)
        height = f.get("height")
        width = f.get("width")
        media.append({
            "url": u,
            "quality": f.get("format_note") or f.get("format") or None,
            "width": width,
            "height": height,
            "ext": f.get("ext"),
            "mime": f.get("mime_type") if f.get("mime_type") else None,
            "has_audio": has_audio,
            "has_video": has_video,
            "filesize": f.get("filesize"),
        })

    upload_date = info.get("upload_date")
    ts = None
    if isinstance(upload_date, str) and re.fullmatch(r"\d{8}", upload_date):
        try:
            ts = datetime.strptime(upload_date, "%Y%m%d").strftime("%Y-%m-%d")
        except ValueError:
            ts = upload_date
    effective_url = info.get("webpage_url") or info.get("original_url") or url

    return {
        "platform": platform,
        "id": str(pick("id", "display_id") or ""),
        "url": effective_url,
        "title": pick("title", "fulltitle"),
        "author": pick("uploader", "channel", "creator"),
        "author_id": pick("uploader_id", "channel_id", "channel_url"),
        "thumbnail": pick("thumbnail"),
        "duration": info.get("duration") or info.get("duration_string"),
        "upload_date": ts,
        "description": pick("description"),
        "engagement": {
            "views": info.get("view_count"),
            "likes": info.get("like_count"),
            "comments": info.get("comment_count"),
            "reposts": info.get("repost_count"),
        },
        "media": media,
        "extractor": "yt-dlp(" + (info.get("extractor_key") or "generic") + ")",
    }


def _try_ytdlp(url: str, platform: str):
    out = _run(
        [YDL_BIN, "--dump-single-json", "--no-playlist", "--no-warnings",
         "--socket-timeout", "15", "--retries", "1", "--no-check-certificates",
         "--extractor-args", YOUTUBE_CLIENTS_WITH_A_COMBINED_FILE,
         url],
        EXTRACT_TIMEOUT_S,
    )
    info = json.loads(out)
    if not isinstance(info, dict):
        raise ExtractError("Empty extractor result.")
    return _normalize_ytdlp_info(info, platform, url)


def _normalize_gallerydl(entries, platform: str, url: str) -> dict:
    """Turn gallery-dl --dump-json output into our normalized response."""
    first = entries[0] if entries else {}
    media = []
    for e in entries:
        u = e.get("file_url") or (e.get("url") if isinstance(e.get("url"), str) else None)
        if not u:
            continue
        media.append({
            "url": u,
            "quality": None,
            "width": e.get("width"),
            "height": e.get("height"),
            "ext": e.get("extension"),
            "mime": e.get("mime_type"),
            "has_audio": e.get("type") == "video",
            "has_video": e.get("type") == "video",
            "filesize": e.get("filesize"),
        })

    def first_of(*keys):
        for e in entries:
            for k in keys:
                v = e.get(k)
                if v:
                    return v
        return None

    return {
        "platform": platform,
        "id": str(first.get("id") or ""),
        "url": url,
        "title": first_of("title") or first.get("title"),
        "author": first_of("author", "uploader", "username"),
        "author_id": first_of("author_id", "uploader_id"),
        "thumbnail": first_of("thumbnail"),
        "duration": None,
        "upload_date": first_of("date"),
        "description": first_of("description"),
        "engagement": {
            "views": first_of("view_count"),
            "likes": first_of("likes"),
            "comments": first_of("comments"),
            "reposts": None,
        },
        "media": media,
        "extractor": "gallery-dl",
    }


def _try_gallerydl(url: str, platform: str):
    out = _run(
        [GDL_BIN, "--dump-json", "--no-download",
         "--retries", "1", url],
        EXTRACT_TIMEOUT_S,
    )
    lines = [l for l in out.splitlines() if l.strip()]
    entries = []
    for l in lines:
        try:
            entries.append(json.loads(l))
        except json.JSONDecodeError:
            continue
    if not entries:
        raise ExtractError("No media found.")
    res = _normalize_gallerydl(entries, platform, url)
    if not res["media"]:
        raise ExtractError("No media URLs found.")
    return res


def _try_oembed(url: str, platform: str):
    endpoint = OEMBED_ENDPOINTS.get(platform)
    if not endpoint:
        raise ExtractError("No oEmbed fallback for this platform.")
    import urllib.error
    import urllib.request
    import urllib.parse
    req = urllib.request.Request(
        endpoint.format(url=urllib.parse.quote(url, safe="")),
        headers={"User-Agent": "InduciveSocialDownloader/1.0 (+https://inducive.ai)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status != 200:
                raise ExtractError(f"oEmbed returned HTTP {resp.status}.")
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
        raise ExtractError(f"oEmbed unavailable: {e}")
    except json.JSONDecodeError:
        raise ExtractError("oEmbed returned invalid JSON.")
    return {
        "platform": platform,
        "id": "",
        "url": url,
        "title": data.get("title"),
        "author": data.get("author_name"),
        "author_id": None,
        "thumbnail": data.get("thumbnail_url"),
        "duration": None,
        "upload_date": None,
        "description": None,
        "engagement": {},
        "media": [],
        "extractor": "oembed",
        "metadata_only": True,
    }


def _unescape_json_url(raw: str) -> str:
    """Undo the JSON string escaping seen in embedded HTML blobs (\\/ for / and
    \\uXXXX code points for &, =, etc.)."""
    s = raw.replace("\\/", "/")
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)


def _try_fxtwitter(url: str, platform: str):
    """X fallback: api.fxtwitter.com/status/{id} returns full tweet JSON incl.
    media.videos[] — confirmed to work from the datacenter egress IP too."""
    import urllib.error
    import urllib.request
    m = re.search(r"(?:x\.com|twitter\.com)/[^/]+/status/(\d+)", url)
    if not m:
        raise ExtractError("Not an X/Twitter status URL.")
    tid = m.group(1)
    req = urllib.request.Request(
        f"https://api.fxtwitter.com/status/{tid}",
        headers={"User-Agent": "InduciveSocialDownloader/1.0 (+https://inducive.ai)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status != 200:
                raise ExtractError(f"fxtwitter returned HTTP {resp.status}.")
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
        raise ExtractError(f"fxtwitter unavailable: {e}")
    except json.JSONDecodeError:
        raise ExtractError("fxtwitter returned invalid JSON.")
    tweet = data.get("tweet") or {}
    author = tweet.get("author") or {}
    media = []
    for v in (tweet.get("media") or {}).get("videos") or []:
        u = v.get("url")
        if not u:
            continue
        media.append({
            "url": u, "quality": v.get("format"), "width": v.get("width"),
            "height": v.get("height"), "ext": None, "mime": None,
            "has_audio": True, "has_video": True, "filesize": None,
        })
    if not media:
        for ph in (tweet.get("media") or {}).get("photos") or []:
            u = ph.get("url")
            if u:
                media.append({
                    "url": u, "quality": None, "width": ph.get("width"),
                    "height": ph.get("height"), "ext": None, "mime": "image/jpeg",
                    "has_audio": False, "has_video": False, "filesize": None,
                })
    if not media:
        raise ExtractError("No media found in fxtwitter response.")
    return {
        "platform": platform,
        "id": str(tweet.get("id") or tid),
        "url": tweet.get("url") or url,
        "title": tweet.get("text"),
        "author": author.get("name"),
        "author_id": author.get("screen_name"),
        "thumbnail": None,
        "duration": None,
        "upload_date": None,
        "description": None,
        "engagement": {
            "views": None,
            "likes": tweet.get("likes"),
            "comments": tweet.get("replies"),
            "reposts": tweet.get("retweets"),
        },
        "media": media,
        "extractor": "fxtwitter",
    }


def _try_facebook_embed(url: str, platform: str):
    """Facebook fallback: the public embed player plugins/video.php?href=<post>
    inlines real fbcdn hd_src/sd_src URLs — confirmed from the DC egress IP."""
    import urllib.error
    import urllib.parse
    import urllib.request
    src = "https://www.facebook.com/plugins/video.php?href=" + urllib.parse.quote(url, safe="")
    req = urllib.request.Request(
        src,
        headers={"User-Agent": "Mozilla/5.0 (compatible; InduciveSocialDownloader/1.0; +https://inducive.ai)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            if resp.status != 200:
                raise ExtractError(f"facebook embed returned HTTP {resp.status}.")
            html = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
        raise ExtractError(f"facebook embed unavailable: {e}")
    media = []
    for key, quality in (("hd_src", "hd"), ("sd_src", "sd")):
        m = re.search(rf'"{key}"\s*:\s*"([^"]+)"', html)
        if not m:
            continue
        media.append({
            "url": _unescape_json_url(m.group(1)),
            "quality": quality, "width": None, "height": None, "ext": "mp4",
            "mime": "video/mp4", "has_audio": True, "has_video": True,
            "filesize": None,
        })
    if not media:
        raise ExtractError("No media found in facebook embed player.")
    return {
        "platform": platform,
        "id": "",
        "url": url,
        "title": None,
        "author": None,
        "author_id": None,
        "thumbnail": None,
        "duration": None,
        "upload_date": None,
        "description": None,
        "engagement": {},
        "media": media,
        "extractor": "facebook-embed",
    }


# Fallback chain per platform, tried in order. yt-dlp is the primary source for
# all four; the platform-specific fallbacks are confirmed to survive the
# datacenter egress IP (re-tested live 2026-12-20, zero cookies).
PLATFORM_FALLBACKS: dict[str, list[tuple[str, Callable]]] = {
    "youtube": [("yt-dlp", _try_ytdlp), ("oembed", _try_oembed)],
    "instagram": [("yt-dlp", _try_ytdlp), ("gallery-dl", _try_gallerydl)],
    "x": [("yt-dlp", _try_ytdlp), ("fxtwitter", _try_fxtwitter), ("gallery-dl", _try_gallerydl)],
    "facebook": [("yt-dlp", _try_ytdlp), ("embed", _try_facebook_embed), ("oembed", _try_oembed)],
}


def resolve(url: str, platform: str) -> dict:
    """Run the per-platform fallback chain; raise ExtractError if all fail."""
    errors: list[str] = []
    for label, fn in PLATFORM_FALLBACKS.get(platform, []):
        if label == "gallery-dl" and platform not in GALLERY_DL_PLATFORMS:
            continue
        try:
            return fn(url, platform)
        except ExtractError as e:
            errors.append(f"{label}: {e.reason}")
        except Exception as e:  # defensive: never let an unexpected exception bubble
            errors.append(f"{label}: {type(e).__name__}: {e}")
    if not errors:
        raise ExtractError("No source available for this platform.")
    raise ExtractError("Could not resolve media from any source: " + " | ".join(errors))
