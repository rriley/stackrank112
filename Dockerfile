FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install dependencies first so code changes don't invalidate this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY stackrank ./stackrank
# Don't depend on the host checkout's permissions: the app runs as a non-root user.
RUN uv sync --frozen --no-dev && chmod -R a+rX /app

# The database lives in /data (bind-mount a host directory there). The entrypoint
# fixes its ownership and then runs the app as PUID:PGID, never as root.
COPY --chmod=0755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN mkdir -p /data

ENV STACKRANK_DB=/data/stackrank.db \
    PUID=1000 \
    PGID=1000
EXPOSE 8000

ENTRYPOINT ["docker-entrypoint.sh"]

CMD ["uvicorn", "stackrank.main:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
