# Build stage for the Vue interface (app/frontend_dist). The base image is pinned by version and digest, the
# packages come from package-lock.json (`npm ci`) and no install script runs. `--build-arg WITH_FRONTEND=0`
# skips the stage (an image without the Vue interface; REFCLIPS_VUE_HOSTS must then stay empty).
FROM node:24.23.0-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS frontend-build
ARG WITH_FRONTEND=1
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN if [ "$WITH_FRONTEND" = 1 ]; then npm ci --ignore-scripts --no-audit --no-fund; fi
COPY frontend/ ./
RUN if [ "$WITH_FRONTEND" = 1 ]; then npm run build; else mkdir dist; fi

# One image for the web server (app) and the worker; they differ only in the command.
FROM python:3.12-slim-bookworm

# pango and harfbuzz-subset are WeasyPrint's native libraries (PDF export of the self-assessment sheet); Carlito
# is the free font metric-compatible with Calibri, which the Excel original uses.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
        fonts-crosextra-carlito \
    && rm -rf /var/lib/apt/lists/*

# Fixed UID/GID (can be changed when the data is on a plain host directory).
ARG APP_UID=1000
ARG APP_GID=1000
RUN groupadd --gid "$APP_GID" app \
    && useradd --uid "$APP_UID" --gid "$APP_GID" --no-create-home --shell /usr/sbin/nologin app

# The app user has no home directory; without a writable XDG_CACHE_HOME fontconfig logs an error on every PDF.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    REFCLIPS_DATA_DIR=/data \
    XDG_CACHE_HOME=/tmp/.cache \
    UVICORN_WS_MAX_SIZE=65536

WORKDIR /srv/app

# Dependencies before code, so a code change does not invalidate this layer. The `zoneinfo` timezone
# database (Europe/Warsaw) comes from the tzdata package in requirements.txt, not from the image's
# system.
COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY --from=frontend-build /frontend/dist ./app/frontend_dist

# Version shown in the page footer (logged-in users). GitHub Actions passes it as --build-arg
# REFCLIPS_VERSION=vX.Y.Z; manual builds stay "dev". Placed after installing dependencies and copying
# the code, so a version change does not invalidate earlier layers.
ARG REFCLIPS_VERSION=dev
ENV REFCLIPS_VERSION=$REFCLIPS_VERSION

# The data directory is created and handed to the user before VOLUME: a new empty volume inherits this
# owner, so the first start does not fail on permissions.
RUN mkdir /data && chown app:app /data
VOLUME /data

USER app
EXPOSE 8000

# /login is public and leaks nothing; it checks that the server answers and templates render.
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/login', timeout=4).status == 200 else 1)"]

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
