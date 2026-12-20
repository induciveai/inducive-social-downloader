"""Unit tests for the HTTP service (gateway lock + validation). No network."""
import os

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod

SECRET = "test-secret-123"
os.environ["GATEWAY_SECRET"] = SECRET

main_mod.GATEWAY_SECRET = SECRET

from app.main import app  # noqa: E402  (import after env is set)

client = TestClient(app)


def test_health_is_public_and_shaped():
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["service"] == "social-downloader"
    for p in ("youtube", "tiktok", "instagram", "x", "facebook"):
        assert p in body["platforms"]


def test_platforms_is_public():
    r = client.get("/platforms")
    assert r.status_code == 200
    assert set(r.json()["platforms"]) == {"youtube", "tiktok", "instagram", "x", "facebook"}


def test_direct_resolve_without_secret_is_401():
    r = client.post("/resolve", json={"url": "https://www.youtube.com/watch?v=x"})
    assert r.status_code == 401


def test_direct_resolve_with_wrong_secret_is_401():
    r = client.post(
        "/resolve",
        json={"url": "https://www.youtube.com/watch?v=x"},
        headers={"x-inducive-social-downloader-secret": "wrong"},
    )
    assert r.status_code == 401


def test_resolve_missing_url_is_400():
    r = client.post(
        "/resolve",
        json={},
        headers={"x-inducive-social-downloader-secret": SECRET},
    )
    assert r.status_code == 400


def test_resolve_ssrf_is_403_with_secret():
    r = client.post(
        "/resolve",
        json={"url": "http://169.254.169.254/latest/meta-data/"},
        headers={"x-inducive-social-downloader-secret": SECRET},
    )
    assert r.status_code == 403


def test_resolve_unsupported_domain_is_400():
    r = client.post(
        "/resolve",
        json={"url": "https://example.com/video"},
        headers={"x-inducive-social-downloader-secret": SECRET},
    )
    assert r.status_code == 400
