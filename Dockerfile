# almanac: one image. FastAPI serves the API; the same image runs the backup sidecar.
FROM python:3.12-slim AS runtime
COPY --from=ghcr.io/astral-sh/uv:0.12.13 /uv /usr/local/bin/uv
WORKDIR /app

COPY server/pyproject.toml server/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# server code, migrations and the backup script (alembic.ini, migrations/ and scripts/ live in server/)
COPY server/src ./src
COPY server/migrations ./migrations
COPY server/alembic.ini ./alembic.ini
COPY server/scripts ./scripts
RUN uv sync --frozen --no-dev
# Fail the build if the app cannot be imported with only the runtime dependencies.
RUN /app/.venv/bin/python -c "import almanac.app, almanac.importer, almanac.cli"

# non-root; /data and /backups are the volumes (host dirs must be owned by uid 10001)
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin almanac \
    && mkdir -p /data /backups && chown almanac /data /backups

# No time zone is baked in: set ALMANAC_TZ for the app (and TZ for the backup's schedule).
ENV ALMANAC_DATA_DIR=/data \
    PATH="/app/.venv/bin:$PATH"
USER almanac
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/healthz')"

CMD ["uvicorn", "almanac.main:app", "--host", "0.0.0.0", "--port", "8000"]
