"""Unit tests for SSRF hardening (deterministic — no network)."""
import pytest

from app.ssrf import SSRFError, validate_target, platform_for_host


def test_whitelists_supported_platforms():
    cases = {
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ": "youtube",
        "https://youtu.be/dQw4w9WgXcQ": "youtube",
        "https://m.youtube.com/watch?v=dQw4w9WgXcQ": "youtube",
        "https://www.tiktok.com/@user/video/123": "tiktok",
        "https://vm.tiktok.com/abc/": "tiktok",
        "https://www.instagram.com/p/ABC123/": "instagram",
        "https://x.com/user/status/123": "x",
        "https://twitter.com/user/status/123": "x",
        "https://mobile.twitter.com/user/status/123": "x",
        "https://www.facebook.com/user/videos/123/": "facebook",
        "https://fb.watch/abc123": "facebook",
        "https://fb.com/123": "facebook",
    }
    for url, plat in cases.items():
        final, got = validate_target(url)
        assert got == plat, f"{url}: expected {plat}, got {got}"


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/",
    "http://127.0.0.1:9200/_cat/indices",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.5/",
    "http://192.168.1.1/",
    "http://172.16.0.1/",
    "http://172.31.255.255/",
    "http://[::1]/",
    "http://[::ffff:169.254.169.254]/",
    "http://metadata.google.internal/",
    "http://localhost:8080/",
    "http://2130706433/",       # 127.0.0.1 as integer
    "http://2852039166/",       # 169.254.169.254 as integer
])
def test_blocks_private_and_internal(url):
    with pytest.raises(SSRFError) as exc:
        validate_target(url)
    assert exc.value.status in (400, 403)


def test_rejects_unsupported_domain():
    with pytest.raises(SSRFError) as exc:
        validate_target("https://example.com/video")
    assert exc.value.status == 400
    assert "Unsupported" in exc.value.message


def test_rejects_non_http():
    with pytest.raises(SSRFError):
        validate_target("ftp://example.com/x")
    with pytest.raises(SSRFError):
        validate_target("file:///etc/passwd")


def test_rejects_embedded_credentials():
    with pytest.raises(SSRFError) as exc:
        validate_target("https://user:pass@www.youtube.com/watch?v=x")
    assert exc.value.status == 400


def test_platform_for_host_subdomains():
    assert platform_for_host("www.youtube.com") == "youtube"
    assert platform_for_host("youtube.com") == "youtube"
    assert platform_for_host("evil.youtube.com.attacker.com") is None
    assert platform_for_host("x.com") == "x"
