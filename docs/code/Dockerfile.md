# Dockerfile

**What this file does.** It describes how to build the container images of the game server. It is a **multi-stage** build: a shared `base` stage (Python plus the game's language files), a `test` stage that runs the whole unit-test suite during the build, and a `runtime` stage — the image that is actually run, locally by `compose.yaml` and in the cloud (pushed to GHCR by the GitHub workflows). The runtime image runs as a non-root user, keeps its data in `/data`, and starts the server with TLS by default.

## Where it fits

| Direction | File | How |
|---|---|---|
| used by | `compose.yaml` | service `game` builds `target: runtime` with the extra context `assets`; service `certs` reuses the image |
| used by | `.github/workflows/build.yml` | builds `target: test` (amd64) then `target: runtime` (arm64) and optionally pushes it |
| documented in | `README.md` (Docker section), `docs/deployment.md` | |
| ignores files via | `.dockerignore` | keeps `.git`, databases, certs, caches out of the build context |
| needs | `../tfm-assets/assets` | passed as the named build context `assets`; only `www.transformice.com/langues/` is copied |
| runs | `server/__main__.py` (`python -m server`), `tools/certs.py`, `tools/maps_sync.py` | |

```mermaid
flowchart TB
    py[python:3.14-slim pinned by digest] --> base[stage base: env + language files]
    assets[(build context 'assets' = tfm-assets/assets)] -->|COPY langues/| base
    base --> test[stage test: copy server, tools, tests; run unittest]
    base --> runtime[stage runtime: user tfm, server + 2 tools, healthcheck]
    runtime --> compose[compose.yaml game / certs]
    runtime --> ghcr[(ghcr.io/hockpond/tfm-server)]
```

## Key ideas

| Term | Meaning |
|---|---|
| Image / container | An image is a packaged filesystem plus a start command; a container is a running instance of it. |
| Stage | Each `FROM ... AS name` starts a new image. Later stages can start from earlier ones. `--target name` builds only up to that stage. |
| Build context | The files sent to the builder (`.` = this repo). A **named** extra context (`--build-context assets=PATH`) is a second folder that `COPY --from=assets` can read. |
| Digest | `@sha256:...` identifies one exact image build, unlike a tag such as `3.14-slim`, which can move. |
| BuildKit | Docker's modern builder; the `# syntax=` line picks its Dockerfile parser version. |
| uid 10001 | A fixed numeric user id, so file ownership on bind mounts is predictable (`chown -R 10001:10001 certs`). |
| Healthcheck | A command Docker runs periodically; failing it marks the container unhealthy. |
| ENTRYPOINT vs CMD | ENTRYPOINT is the fixed program; CMD supplies default extra arguments that `docker run IMAGE ...args` replaces. |

## Walkthrough

### Line 1 — Parser directive

```dockerfile
# syntax=docker/dockerfile:1
```

- Must be the very first line. Tells BuildKit to use the latest stable 1.x Dockerfile syntax, which supports named build contexts (`COPY --from=assets`).

### Lines 2–5 — Usage comment

```dockerfile
# Game server image. Needs the tfm-assets language files as the extra build context "assets":
#   docker build --build-context assets=../tfm-assets/assets -t tfm-server .
#   docker run -p 127.0.0.1:11801:11801 -v tfm-data:/data tfm-server
# or `docker compose up` (compose.yaml builds both servers).
```

- How to build by hand: the `assets` context must point at the `tfm-assets` checkout's `assets` folder.
- How to run: publish port 11801 on localhost only and keep data in a named volume `tfm-data`.
- `docker compose up` does the same with both servers.

### Lines 6–7 — Pinned base image

```dockerfile
# pinned by digest for reproducible builds; bump tag and digest together
ARG PYTHON_IMAGE=python:3.14-slim@sha256:a2b82f3c48559aa0a8446d9af49826b6e2b2016f4cd2afabfe6013ec53729170
```

- An `ARG` before the first `FROM` is a global build argument usable in `FROM` lines.
- Python 3.14 slim (Debian with a minimal Python), pinned by digest so every build uses the same bytes. The comment reminds you to update tag and digest together. Can be overridden with `--build-arg PYTHON_IMAGE=...`.

### Line 9 — Stage `base`

```dockerfile
FROM ${PYTHON_IMAGE} AS base
```

- Starts from the pinned Python image; the other two stages build on it.

### Lines 10–12 — Environment variables

```dockerfile
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TFM_ASSETS=/opt/tfm-assets
```

- `PYTHONDONTWRITEBYTECODE=1`: do not write `.pyc` files (the runtime filesystem is read-only, and they would only bloat layers).
- `PYTHONUNBUFFERED=1`: print/log output is flushed immediately, so `docker logs` shows it at once.
- `TFM_ASSETS=/opt/tfm-assets`: read by `server/game/translations.py` to find the language files.

### Line 13 — Working directory

```dockerfile
WORKDIR /app
```

- `/app` is where the code goes and where commands run, so `python -m server` finds the `server` package.

### Line 14 — Copy the language files

```dockerfile
COPY --from=assets www.transformice.com/langues/ /opt/tfm-assets/www.transformice.com/langues/
```

- From the named context `assets`, copy only the `langues` folder (translated game messages). The rest of the assets stays out of the image.

### Lines 16–20 — Stage `test`

```dockerfile
FROM base AS test
COPY server/ server/
COPY tools/ tools/
COPY tests/ tests/
RUN python -m unittest discover -s tests
```

- Copies the server, tools and tests, then runs the suite. If any test fails, the build fails.
- The tests start real servers on random loopback ports inside the build container; no network access is needed.
- This stage is never shipped; build it with `docker build --target test --build-context assets=../tfm-assets/assets .`.

### Lines 22–25 — Stage `runtime`: non-root user and data directory

```dockerfile
FROM base AS runtime
RUN groupadd --system --gid 10001 tfm \
 && useradd --system --uid 10001 --gid tfm --no-create-home --shell /usr/sbin/nologin tfm \
 && install --directory --owner tfm --group tfm /data
```

- Creates system group and user `tfm` with id 10001, no home directory and no login shell.
- `install --directory --owner tfm --group tfm /data` creates `/data` owned by that user, so the server can write the SQLite database there.
- All in one `RUN` (joined with `&&`) to make a single layer.

### Lines 26–27 — Copy only what runs

```dockerfile
COPY server/ server/
COPY tools/certs.py tools/maps_sync.py tools/
```

- The `server` package (including `server/data/` JSON and XML) and two tools the cloud VM uses: `certs.py` (renews the game certificate) and `maps_sync.py` (imports maps). Tests and other tools are left out.

### Line 28 — Drop root

```dockerfile
USER tfm
```

- Every later instruction and the running container use user `tfm`.

### Lines 29–30 — Volume and port

```dockerfile
VOLUME /data
EXPOSE 11801
```

- `VOLUME /data` marks the database directory as persistent storage (an anonymous volume is created if nothing is mounted).
- `EXPOSE 11801` documents the game port; it does not publish it (that is `-p` / `ports:`).

### Lines 31–32 — Healthcheck

```dockerfile
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1', 11801), 2).close()"]
```

- Every 30 s, try a TCP connection to the game port with a 2 s timeout (Docker kills the check after 3 s). After a 10 s start grace period, 3 failures in a row mark the container unhealthy.
- Uses Python itself, so no `curl` or `nc` is needed in the image.

### Lines 33–34 — Start command

```dockerfile
ENTRYPOINT ["python", "-m", "server", "--host", "0.0.0.0", "--db", "/data/accounts.db"]
CMD ["--tls-cert", "/certs/server.pem", "--tls-key", "/certs/server.key"]
```

- ENTRYPOINT: run the server listening on all interfaces inside the container (`0.0.0.0`, needed for port publishing) with the database at `/data/accounts.db`.
- CMD (default extra arguments): TLS certificate and key from `/certs`. Override CMD with `--plaintext` when something in front terminates TLS; the server refuses plaintext on a non-loopback host otherwise.

## How it behaves at runtime

1. `docker compose up -d --build` (or the CI workflow) builds `runtime`: base image → language files → user → code.
2. The container starts `python -m server --host 0.0.0.0 --db /data/accounts.db --tls-cert /certs/server.pem --tls-key /certs/server.key` as uid 10001.
3. The server creates `/data/accounts.db` on first use, loads the catalog from `/app/server/data`, and listens on 11801.
4. Docker runs the healthcheck every 30 s; compose waits for `healthy` when called with `--wait`.

## Gotchas

- The build **requires** the `assets` context; without `--build-context assets=...` (or compose's `additional_contexts`) the `COPY --from=assets` fails.
- A plain `docker build .` builds the last stage (`runtime`) and BuildKit skips `test` because nothing depends on it. Tests only run with `--target test`.
- Without `/certs` mounted, the default CMD fails at startup (no certificate files).
- Bind-mounted host folders must be writable/readable by uid 10001 on Linux.
- The image Python (3.14) is newer than the minimum the code supports (3.9, `pyproject.toml`); local runs may use any version in between.
- `server/*.db` is excluded by `.dockerignore`, so a local database never ends up inside the image.
