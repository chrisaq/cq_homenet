FROM node:22-bookworm-slim AS frontend
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ .
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.10.0 AS uv
FROM python:3.13-slim-bookworm AS runtime
ENV PATH="/app/.venv/bin:$PATH" HOMENET_DB=/data/homenet.sqlite3 HOMENET_WEB_DIST=/app/web/dist
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates snmp && rm -rf /var/lib/apt/lists/* \
    && mkdir /data && chown 10001:10001 /data
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
COPY homenet/ homenet/
COPY tools/ tools/
RUN uv sync --locked --no-dev --no-editable
COPY alembic.ini ./
COPY migrations/ migrations/
COPY --from=frontend /web/dist web/dist
USER 10001:10001
EXPOSE 8080
CMD ["sh", "-ec", "alembic upgrade head && exec uvicorn homenet.api:app --host 0.0.0.0 --port 8080"]

FROM runtime AS importer
USER root
RUN uv sync --locked --no-dev --no-editable --extra importers
COPY --from=switch_drivers cq_hasivo /opt/homenet/drivers/cq_hasivo
COPY --from=switch_drivers AGPL-3.0.txt /opt/homenet/drivers/AGPL-3.0.txt
RUN echo 'f38ca8a20610735577dd0d8b5cd072a9fb04cbb988869a32d22c333abfd5c13c  /opt/homenet/drivers/cq_hasivo' | sha256sum --check
ENV HOMENET_HASIVO_DRIVER=/opt/homenet/drivers/cq_hasivo
USER 10001:10001

FROM runtime AS app
