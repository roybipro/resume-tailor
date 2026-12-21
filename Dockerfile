# syntax=docker/dockerfile:1
# One image for the API, the built web app and Typst. docker-compose.yml runs it three ways:
# `migrate` (alembic upgrade head), `web` (app + API on :5174) and `api` (API only on :8010,
# for the browser extension).

FROM node:22-slim AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim AS app
ARG TYPST_VERSION=0.15.1
ARG TARGETARCH
# Fonts: Noto CJK and color emoji for the PDF fallback lists in render/templates/fonts.typ,
# Liberation for the modern template. New Computer Modern ships inside Typst.
# Build with --build-arg FONTS=0 for a smaller image without them (CJK and emoji then fall back
# to whatever Typst has, usually missing glyphs).
ARG FONTS=1
RUN if [ "$FONTS" = "1" ]; then \
      apt-get update \
      && apt-get install -y --no-install-recommends fonts-noto-cjk fonts-noto-color-emoji fonts-liberation \
      && rm -rf /var/lib/apt/lists/*; \
    fi
# Typst from its GitHub release, checked against a pinned SHA-256.
RUN python - <<'PY'
import hashlib, io, os, tarfile, urllib.request
arch = {"amd64": "x86_64", "arm64": "aarch64"}[os.environ.get("TARGETARCH") or "amd64"]
sha = {
    "x86_64": "a6d077d0a95eed5a2eba715b2dae06be954f624ccbf85758a03f389ded33118c",
    "aarch64": "5aa8d74a3d906e60ea12a66ac2f37f8eef1b14cbad7182a745e393a10c23dcee",
}[arch]
version = os.environ["TYPST_VERSION"]
name = f"typst-{arch}-unknown-linux-musl"
url = f"https://github.com/typst/typst/releases/download/v{version}/{name}.tar.xz"
data = urllib.request.urlopen(url, timeout=120).read()
assert hashlib.sha256(data).hexdigest() == sha, "typst checksum mismatch"
with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as tar:
    member = tar.extractfile(f"{name}/typst")
    with open("/usr/local/bin/typst", "wb") as out:
        out.write(member.read())
os.chmod("/usr/local/bin/typst", 0o755)
PY
RUN typst --version

RUN pip install --no-cache-dir uv==0.11.32
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/venv UV_PYTHON_DOWNLOADS=never
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --extra anthropic --no-install-project
COPY backend/ ./
RUN uv sync --frozen --no-dev --extra anthropic
COPY --from=web /src/web/dist /app/web

# Uploads and the auto-generated encryption key live on separate volumes (see docker-compose.yml).
RUN useradd --create-home --uid 10001 rt \
    && mkdir -p /data/storage /data/keys \
    && chown -R rt:rt /data \
    && chmod 700 /data/keys
USER rt
ENV PATH=/app/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    RT_WEB_DIST=/app/web \
    RT_STORAGE_DIR=/data/storage \
    RT_FERNET_KEY_FILE=/data/keys/fernet.key
EXPOSE 5174 8010
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=5 \
    CMD ["python", "-c", "import os,sys,urllib.request as u; p=os.environ.get('RT_HEALTH_PATH','/api/health'); port=os.environ.get('RT_PORT','5174'); sys.exit(0 if u.urlopen(f'http://localhost:{port}{p}', timeout=4).status == 200 else 1)"]
CMD ["uvicorn", "app.serve:app", "--host", "0.0.0.0", "--port", "5174"]
