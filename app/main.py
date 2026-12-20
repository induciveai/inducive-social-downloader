"""Social Downloader API — Inducive (inducive.ai).

Multi-platform media URL resolver: POST /resolve turns a public YouTube,
TikTok, Instagram, X (Twitter) or Facebook post URL into normalized metadata
plus a list of direct media URLs (and formats). We return URLs + metadata only
and never proxy, re-host or store the media.

Served through the api.market gateway; locked to the gateway by a backend-auth
API-Key header + shared secret so every call is billed and direct calls 401.
"""
from __future__ import annotations

import hmac
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import extractors
from .prober import PLATFORMS, get_prober
from .ssrf import SSRFError, validate_target

SECRET_HEADER = os.environ.get("SECRET_HEADER", "x-inducive-social-downloader-secret")
GATEWAY_SECRET = os.environ.get("GATEWAY_SECRET", "")
STORE_URL = os.environ.get("STORE_URL", "https://api.market/store/inducive/social-downloader")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Kick off the background per-platform health prober (first pass runs at once).
    get_prober().start()
    yield


app = FastAPI(
    title="Social Downloader API",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


def _json(data, status: int = 200):
    return JSONResponse(
        data,
        status_code=status,
        headers={
            "content-type": "application/json; charset=utf-8",
            "access-control-allow-origin": "*",
        },
    )


def _authorized(request: Request) -> bool:
    secret = GATEWAY_SECRET or ""
    provided = request.headers.get(SECRET_HEADER, "") or ""
    if not secret or not provided:
        return False
    return hmac.compare_digest(provided, secret)


@app.middleware("http")
async def _gateway_lock(request: Request, call_next):
    path = request.url.path
    if request.method == "OPTIONS":
        return JSONResponse({"ok": True}, headers={"access-control-allow-origin": "*"})
    if path in ("/health", "/platforms"):
        return await call_next(request)
    if not _authorized(request):
        return _json({"error": f"Use this API through {STORE_URL}"}, 401)
    return await call_next(request)


@app.get("/health")
def health():
    prober = get_prober()
    snap = prober.snapshot()
    ok = all(v["status"] == "ok" for v in snap.values())
    return _json({
        "ok": ok,
        "service": "social-downloader",
        "gateway": STORE_URL,
        "platforms": snap,
    })


@app.get("/platforms")
def platforms():
    return _json({
        "platforms": PLATFORMS,
        "endpoints": {
            "/resolve": {"method": "POST", "body": {"url": "https://..."}},
            "/health": {"method": "GET"},
            "/platforms": {"method": "GET"},
        },
    })


@app.post("/resolve")
async def resolve(request: Request):
    body = {}
    try:
        data = await request.json()
        if isinstance(data, dict):
            body = data
    except Exception:
        # also accept form-encoded url
        form = await request.form()
        body = {k: v for k, v in form.items()}

    raw = body.get("url")
    if raw is None or str(raw).strip() == "":
        return _json({"error": 'Missing "url". Send JSON {"url":"https://..."} or form field "url".'}, 400)

    try:
        url, platform = validate_target(str(raw))
    except SSRFError as e:
        return _json({"error": e.message}, e.status)

    try:
        result = extractors.resolve(url, platform)
    except extractors.ExtractError as e:
        return _json({"error": e.reason, "platform": platform}, e.status)

    return _json(result, 200)


@app.get("/")
def index():
    return _json({
        "name": "Social Downloader API",
        "description": "Resolve a public social post URL to media URLs + metadata (YouTube, TikTok, Instagram, X, Facebook).",
        "gateway": STORE_URL,
        "endpoints": {
            "/resolve": {"method": "POST", "body": {"url": "https://..."}},
            "/platforms": {"method": "GET"},
            "/health": {"method": "GET"},
        },
    })
