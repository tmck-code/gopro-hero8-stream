# syntax=docker/dockerfile:1

# Builder: pinned uv image, managed Python, dependencies only. App code is not present
# here, so editing it never invalidates the `uv sync` layer.
FROM ghcr.io/astral-sh/uv:0.11-trixie-slim AS uv-builder

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
ENV UV_PYTHON_INSTALL_DIR=/python
ENV UV_PYTHON_PREFERENCE=only-managed
RUN uv python install 3.14
WORKDIR /app

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=README.md,target=README.md \
    uv sync --locked --no-dev --no-install-project

FROM debian:trixie-slim AS app
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 999 appuser \
    && useradd --system --gid 999 --uid 999 --create-home appuser

COPY --link --from=uv-builder --chown=999:999 /app/.venv /app/.venv
COPY --link --from=uv-builder --chown=999:999 /python /python
COPY --chown=999:999 ./gopro_live /app/gopro_live

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
EXPOSE 8080
USER 999

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/', timeout=2)"]

CMD ["python", "-m", "gopro_live", "serve", "--host", "0.0.0.0", "--port", "8080"]
