FROM python:3.12-slim AS base

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.11.24 /uv /uvx /bin/

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project


FROM base AS test

# The release tests make throwaway git repositories, and several tests read files beside
# the source tree (examples/, deploy/), so the test image keeps git and an editable install.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
RUN uv sync --locked --all-groups --no-install-project
COPY src ./src
COPY examples ./examples
COPY deploy ./deploy
COPY scripts ./scripts
COPY tests ./tests
COPY Dockerfile .dockerignore docker-compose.yml ./
RUN uv sync --locked --all-groups


FROM base AS runtime

RUN groupadd --system --gid 10001 wasel \
    && useradd --system --uid 10001 --gid wasel --create-home wasel \
    && mkdir -p /data \
    && chown -R wasel:wasel /data

COPY src ./src
COPY examples ./examples
COPY deploy ./deploy
RUN uv sync --locked --no-dev --no-editable \
    && chown -R wasel:wasel /app

USER wasel
VOLUME ["/data"]
EXPOSE 8780

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; port = os.environ.get('WASEL_PORT', '8780'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3).read()"]

CMD ["python", "-m", "wasel_runtime", "--settings", "/app/deploy/service.toml", "serve", "--auto-init", "--host", "0.0.0.0"]
