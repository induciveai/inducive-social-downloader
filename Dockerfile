# Pinned so a rebuild cannot silently pull a different base; bump the digest for security updates.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# Rust/glibc not needed: we never download or re-encode media, only resolve to
# direct URLs (--dump-json), so no ffmpeg and no media codecs are required.

EXPOSE 443

# Serves HTTPS directly; the self-signed cert is mounted from the host at
# /certs (Cloudflare SSL mode is "full", which does not validate it).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "443", \
     "--ssl-certfile", "/certs/tls.crt", "--ssl-keyfile", "/certs/tls.key", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--workers", "2"]
