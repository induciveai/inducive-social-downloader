"""SSRF hardening for the social-downloader service.

Mirrors Feedline's (Cloudflare Worker) host-block logic, ported to Python, so a
caller cannot point the resolver at the box itself, the cloud metadata endpoint,
or any other private/link-local/internal address.

Two layers of defence:
1. A platform whitelist: the submitted URL must be a supported social post URL.
2. A private-range block on the (already whitelisted) host, as defence in depth
   against a degenerate host edge case.
"""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

# Host suffixes we accept. Everything else is refused up front (white-list, so an
# arbitrary IP or intranet name cannot even reach the extractors).
PLATFORM_HOST_SUFFIXES: dict[str, str] = {
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "m.youtube.com": "youtube",
    "tiktok.com": "tiktok",
    "vm.tiktok.com": "tiktok",
    "instagram.com": "instagram",
    "facebook.com": "facebook",
    "fb.watch": "facebook",
    "fb.com": "facebook",
    "twitter.com": "x",
    "x.com": "x",
    "mobile.twitter.com": "x",
}

BLOCKED_HOST_EXACT = {
    "localhost",
    "metadata",
    "metadata.google.internal",
}

BLOCKED_HOST_SUFFIXES = (
    ".localhost", ".local", ".internal", ".home", ".lan", ".corp", ".test",
    ".example", ".invalid", ".onion",
)


class SSRFError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _ipv4_private(parts: list[int]) -> bool:
    a, b, c, _d = parts
    if a in (0, 10, 127):
        return True
    if a == 100 and 64 <= b <= 127:
        return True
    if a == 169 and b == 254:
        return True
    if a == 172 and 16 <= b <= 31:
        return True
    if a == 192 and b == 0:
        return True
    if a == 192 and b == 168:
        return True
    if a == 198 and b in (18, 19):
        return True
    if a == 198 and b == 51 and c == 100:
        return True
    if a == 203 and b == 0 and c == 113:
        return True
    if a >= 224:
        return True
    return False


def _host_blocked(hostname: str | None) -> bool:
    h = (hostname or "").strip().strip("[]").lower()
    if not h:
        return True
    # Decimal / integer IP form.
    if re.fullmatch(r"\d+", h):
        n = int(h)
        if n <= 0xFFFFFFFF:
            return _ipv4_private(
                [(n >> 24) & 255, (n >> 16) & 255, (n >> 8) & 255, n & 255]
            )
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        ip = None
    if ip is not None:
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if isinstance(ip, ipaddress.IPv4Address):
            return _ipv4_private(list(map(int, str(ip).split("."))))
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified
    # IPv6 textual forms not caught above (e.g. fe80::, ::ffff:a.b.c.d).
    if ":" in h:
        return True
    if "." not in h:
        return True
    if h in BLOCKED_HOST_EXACT:
        return True
    for suffix in BLOCKED_HOST_SUFFIXES:
        if h.endswith(suffix):
            return True
    return False


def platform_for_host(hostname: str | None) -> str | None:
    h = (hostname or "").strip().strip(".").lower()
    # Exact or subdomain match (e.g. www.youtube.com -> youtube.com suffix).
    for suffix, platform in PLATFORM_HOST_SUFFIXES.items():
        if h == suffix or h.endswith("." + suffix):
            return platform
    return None


def validate_target(raw: str, *, for_oembed: bool = False) -> tuple[str, str]:
    """Validate + normalise a URL. Returns (final_url_string, platform).

    Raises SSRFError on any refusal (400/403).
    """
    text = (raw or "").strip()
    if not text:
        raise SSRFError(400, "Missing URL.")
    try:
        parts = urlsplit(text)
    except ValueError:
        raise SSRFError(400, "Invalid URL.")
    if parts.scheme not in ("http", "https"):
        raise SSRFError(400, "Only http/https URLs are allowed.")
    if parts.username or parts.password:
        raise SSRFError(400, "URLs with embedded credentials are not allowed.")
    host = parts.hostname
    if not host:
        raise SSRFError(400, "Invalid URL: no host.")
    if _host_blocked(host):
        raise SSRFError(403, "Refusing to fetch this address (private, link-local or internal network).")
    platform = platform_for_host(host)
    if platform is None:
        raise SSRFError(400, "Unsupported site. Supported: YouTube, TikTok, Instagram, X (Twitter), Facebook.")
    return parts.geturl(), platform
