# Social Downloader API — Inducive

Resolve a public YouTube, TikTok, Instagram, X (Twitter) or Facebook post URL to
normalized metadata plus direct media URLs. Sold through the
[api.market](https://api.market/store/inducive/social-downloader) gateway.

- `POST /resolve {url}` → normalized JSON (platform, id, title, author, thumbnail,
  duration, upload date, engagement, `media[]` with direct URLs + formats).
- `GET /platforms` → supported platforms.
- `GET /health` → cached per-platform status from a background probe (yt-dlp → gallery-dl → oEmbed).

We return URLs + metadata only — media is never proxied, re-hosted or stored.
Public content only, no login.

## Reliability design

Per platform, a fallback chain: **yt-dlp** (primary, all 5) → **gallery-dl**
(secondary, Instagram/X/TikTok) → **oEmbed** (metadata fallback, YouTube/TikTok/
Facebook). A single source break is non-fatal; `/health` surfaces the break the
day it happens.

## Hardening

- **SSRF**: URL is whitelisted to supported platform hosts *and* private/
  loopback/link-local/169.254.169.254 addresses (IPv4 + IPv6 + integer forms) are
  refused with 403 before any extractor runs.
- **Gateway lock**: origin is locked to the api.market gateway by a backend-auth
  API-Key header + shared secret; direct calls 401.
- **Timeouts + caps**: every extractor runs under a hard timeout with a 2 MB
  output cap.

## Run

```bash
# local (HTTP, no TLS)
pip install -r requirements.txt -r requirements-dev.txt
GATEWAY_SECRET=dev-secret uvicorn app.main:app --host 127.0.0.1 --port 8000

# tests
pytest -q
```

Production: `docker compose up -d --build` on the deploy host (Ubuntu, Docker).
The container serves HTTPS on 443 with a self-signed cert mounted from `./certs`
(Cloudflare SSL mode "full" does not validate it). `GATEWAY_SECRET` comes from
`.env` (never committed).

## Endpoints (through the gateway)

```
POST https://prod.api.market/api/v1/inducive/social-downloader/resolve
GET  https://prod.api.market/api/v1/inducive/social-downloader/platforms
GET  https://prod.api.market/api/v1/inducive/social-downloader/health
```
