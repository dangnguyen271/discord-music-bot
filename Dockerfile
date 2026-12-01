# syntax=docker/dockerfile:1
# Music bot image. Build and run with docker compose (see README / deploy/update.sh).
ARG PYTHON_VERSION=3.13.18
ARG DENO_VERSION=2.9.8
ARG UV_VERSION=0.13.10

FROM denoland/deno:bin-${DENO_VERSION} AS deno
FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

FROM python:${PYTHON_VERSION}-slim-trixie

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

COPY --from=deno /deno /usr/local/bin/deno
COPY --from=uv /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    DENO_NO_UPDATE_CHECK=1

WORKDIR /app

# Locked dependencies first (cached until pyproject.toml / uv.lock change).
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
# README is only needed to build the project itself (pyproject readme); copying it here
# keeps README edits from invalidating the dependency layer above.
COPY README.md ./
# --chmod: files must stay readable by the non-root runtime user whatever their host mode.
COPY --chmod=a+rX src ./src
RUN uv sync --frozen --no-dev

# Upgrade ONLY yt-dlp, yt-dlp-ejs and bgutil-ytdlp-pot-provider; deploy/update.sh passes
# the date as YTDLP_CACHEBUST so the daily rebuild fetches fresh versions.
# NEVER upgrade davey or discord.py: davey is pinned to 0.1.7 because davey 0.2.0 makes
# voice silent with discord.py 2.7.1. The check below fails the build if either moved,
# and the imports make a broken release fail the build (the old bot keeps running).
ARG YTDLP_CACHEBUST=none
RUN echo "yt-dlp cache bust: ${YTDLP_CACHEBUST}" \
 && uv pip install --python /app/.venv/bin/python \
      --upgrade-package yt-dlp --upgrade-package yt-dlp-ejs --upgrade-package bgutil-ytdlp-pot-provider \
      "yt-dlp[default]" yt-dlp-ejs bgutil-ytdlp-pot-provider \
 && /app/.venv/bin/python -c "from importlib.metadata import version as v; \
assert v('davey') == '0.1.7', v('davey'); assert v('discord.py') == '2.7.1', v('discord.py'); \
import yt_dlp, musicbot.bot, musicbot.cogs.music, musicbot.cogs.wrap, musicbot.cogs.donate"

# Kept in the image so deploy/update.sh can fingerprint it (a Dockerfile change = new image).
COPY Dockerfile ./Dockerfile

# Non-root user. Its UID/GID must be able to write ./data on the host (see README).
ARG APP_UID=1000
ARG APP_GID=1000
RUN groupadd --gid "${APP_GID}" app \
 && useradd --uid "${APP_UID}" --gid app --create-home --home-dir /home/app app \
 && mkdir -p /app/data && chown app:app /app/data
USER app

CMD ["/app/.venv/bin/python", "-m", "musicbot"]
