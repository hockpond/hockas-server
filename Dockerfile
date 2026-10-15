# syntax=docker/dockerfile:1
# Game server image. Needs the tfm-assets language files as the extra build context "assets":
#   docker build --build-context assets=../tfm-assets/assets -t tfm-server .
#   docker run -p 127.0.0.1:11801:11801 -v tfm-data:/data tfm-server
# or `docker compose up` (compose.yaml builds both servers).
# pinned by digest for reproducible builds; bump tag and digest together
ARG PYTHON_IMAGE=python:3.14-slim@sha256:a2b82f3c48559aa0a8446d9af49826b6e2b2016f4cd2afabfe6013ec53729170

FROM ${PYTHON_IMAGE} AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TFM_ASSETS=/opt/tfm-assets
WORKDIR /app
COPY --from=assets www.transformice.com/langues/ /opt/tfm-assets/www.transformice.com/langues/

FROM base AS test
COPY server/ server/
COPY tools/ tools/
COPY tests/ tests/
RUN python -m unittest discover -s tests

FROM base AS runtime
RUN groupadd --system --gid 10001 tfm \
 && useradd --system --uid 10001 --gid tfm --no-create-home --shell /usr/sbin/nologin tfm \
 && install --directory --owner tfm --group tfm /data
COPY server/ server/
COPY tools/certs.py tools/maps_sync.py tools/
USER tfm
VOLUME /data
EXPOSE 11801
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1', 11801), 2).close()"]
ENTRYPOINT ["python", "server/server.py", "--host", "0.0.0.0", "--db", "/data/accounts.db"]
CMD ["--tls-cert", "/certs/server.pem", "--tls-key", "/certs/server.key"]
