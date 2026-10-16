# compose.yaml

**What this file does.** It is the Docker Compose file for **local** container runs. It starts two services — the game server (`game`, built from this repo's `Dockerfile`) and the asset server (`assets`, built from the sibling `../tfm-assets` checkout) — both reachable only from `127.0.0.1`, both locked down (read-only filesystem, no Linux capabilities, capped logs). A third, optional service (`certs`, enabled with the `certs` profile) renews the game's TLS certificate inside the same image. The cloud deployment does not use this file (it uses Kubernetes manifests in `tfm-infra`).

## Where it fits

| Direction | File | How |
|---|---|---|
| builds | `Dockerfile` (`runtime` target) | service `game`, with the `assets` named context |
| builds | `../tfm-assets` (its own Dockerfile, `runtime` target) | service `assets` |
| used by | `../tfm-client/run.sh --docker` | runs `docker compose --project-directory <tfm-server> -f <tfm-server>/compose.yaml ...` |
| mounts | `server/` (as `/data`), `certs/` (as `/certs`), `~/.tfm/ca` (as `/issuer`, certs service only) | |
| runs | `tools/certs.py renew` | service `certs` |
| documented in | `README.md` (Docker and TLS sections), `docs/deployment.md` | |

```mermaid
flowchart LR
    subgraph host[127.0.0.1 on your machine]
      p1[:11801] --> game
      p2[:8801] --> assets
    end
    game[game: tfm-server:local] -->|depends_on healthy| assets[assets: tfm-assets:local]
    game -->|/data| db[(./server/accounts.db)]
    game -->|/certs read-only| certsdir[(./certs)]
    certs[certs profile: tools/certs.py renew] -->|writes| certsdir
    certs -->|/issuer read-only| ca[(~/.tfm/ca)]
```

## Key ideas

| Term | Meaning |
|---|---|
| Service | One container definition. `docker compose up` starts every service not hidden behind a profile. |
| Profile | `profiles: [certs]` hides a service unless you pass `--profile certs`. |
| `x-` extension field | Top-level keys starting with `x-` are ignored by Compose; they are a place to define reusable YAML. |
| YAML anchor / merge | `&hardening` names a block; `<<: *hardening` copies its keys into another mapping. Keys written after it override the copied ones. |
| `${VAR:-default}` | Use environment variable `VAR`, or `default` when it is unset or empty. |
| Bind mount | A host folder made visible inside the container at a path. |
| Capabilities | Fine-grained root powers in Linux (bind low ports, change file owners...). `cap_drop: ALL` removes them all. |
| `init: true` | Runs a tiny init process as PID 1 that forwards signals and reaps zombie processes, so `docker stop` shuts the server down cleanly. |

## Walkthrough

### Lines 1–7 — Usage comment

```yaml
# Both servers in containers, next to the sibling checkout ../tfm-assets:
#   docker compose up -d --build --wait     (or from tfm-client: ./run.sh --docker)
#   docker compose logs -f game
#   docker compose down
# The game server uses the same server/accounts.db (accounts and maps) as the non-Docker run.
# TLS: certs/ (tools/certs.py renew --name localhost) is mounted read-only; the server reloads renewed files.
#   docker compose --profile certs run --rm certs    renews them from the signing CA in TFM_ISSUER (default ~/.tfm/ca)
```

- Start (build if needed, wait until healthy), follow game logs, stop.
- The game container shares `server/accounts.db` with a non-Docker run, so accounts and maps are the same.
- TLS certificate files in `certs/` are mounted read-only; the server reloads renewed files by itself.
- The `certs` service renews them from the signing CA in `TFM_ISSUER`.

### Line 8 — Project name

```yaml
name: tfm
```

- Fixes the Compose project name to `tfm` (container names like `tfm-game-1`), whatever folder you run from.

### Lines 10–19 — Shared hardening block — process and filesystem

```yaml
x-hardening: &hardening
  init: true
  restart: unless-stopped
  read_only: true
  tmpfs:
    - /tmp
  cap_drop:
    - ALL
  security_opt:
    - no-new-privileges:true
```

- `init: true`: a proper PID 1 (see Key ideas).
- `restart: unless-stopped`: restart after crashes or Docker restarts, unless you stopped it yourself.
- `read_only: true`: the container's root filesystem cannot be written; only mounts are writable.
- `tmpfs: /tmp`: an in-memory writable `/tmp` for libraries that need scratch space.
- `cap_drop: ALL`: no Linux capabilities (the server only needs an unprivileged port).
- `no-new-privileges:true`: processes cannot gain privileges through setuid binaries.

### Lines 20–24 — Shared hardening block — logs

```yaml
  logging:
    driver: local
    options:
      max-size: 10m
      max-file: "3"
```

- The `local` log driver with at most 3 files of 10 MB each, so logs cannot fill the disk. The quotes around `"3"` are needed because driver options must be strings.

### Lines 26–28 — Service `game`

```yaml
services:
  game:
    <<: *hardening
```

- Starts from the shared hardening block.

### Lines 29–33 — `game` build

```yaml
    build:
      context: .
      target: runtime
      additional_contexts:
        assets: ${TFM_ASSETS:-../tfm-assets}/assets
```

- Build this repo's `Dockerfile` up to the `runtime` stage.
- `additional_contexts` provides the named context `assets` the Dockerfile copies the language files from: `../tfm-assets/assets` by default, or `$TFM_ASSETS/assets`.

### Lines 34–36 — `game` image name and port

```yaml
    image: tfm-server:local
    ports:
      - "127.0.0.1:11801:11801"
```

- The built image is tagged `tfm-server:local` (the `certs` service reuses it).
- Publishes container port 11801 on the host's loopback address only: other machines on the network cannot connect.

### Lines 37–42 — `game` data mount

```yaml
    volumes:
      - type: bind
        source: ${TFM_DATA:-./server}
        target: /data
        bind:
          create_host_path: false
```

- Host folder `./server` (or `$TFM_DATA`) becomes `/data`, so `/data/accounts.db` is `server/accounts.db`. The whole folder is mounted (SQLite needs to create journal files next to the database).
- `create_host_path: false`: fail instead of silently creating an empty, root-owned folder when the path is wrong.

### Lines 43–48 — `game` certificate mount

```yaml
      - type: bind
        source: ${TFM_CERTS:-./certs}
        target: /certs
        read_only: true
        bind:
          create_host_path: false
```

- `./certs` (or `$TFM_CERTS`) read-only at `/certs`, where the Dockerfile's default CMD looks for `server.pem` and `server.key`. Missing folder → error, not an empty folder.

### Lines 49–51 — `game` startup order

```yaml
    depends_on:
      assets:
        condition: service_healthy
```

- Waits until the `assets` container reports healthy, so the client can load assets as soon as the game server accepts connections.

### Lines 53–54 — Service `assets`

```yaml
  assets:
    <<: *hardening
```

- Same hardening.

### Lines 55–60 — `assets` build, image and port

```yaml
    build:
      context: ${TFM_ASSETS:-../tfm-assets}
      target: runtime
    image: tfm-assets:local
    ports:
      - "127.0.0.1:8801:8801"
```

- Built from the `tfm-assets` checkout (its own Dockerfile, `runtime` stage), tagged `tfm-assets:local`, published on `127.0.0.1:8801`.

### Lines 62–65 — Service `certs` — profile and restart

```yaml
  certs:
    <<: *hardening
    profiles: [certs]
    restart: "no"
```

- Only runs with `--profile certs`. `restart: "no"` overrides the inherited `unless-stopped`: it is a one-shot job. The quotes matter: bare `no` is a YAML boolean.

### Lines 66–69 — `certs` command and network

```yaml
    image: tfm-server:local
    entrypoint: ["python", "tools/certs.py"]
    command: ["renew", "--issuer", "/issuer", "--out", "/certs", "--name", "${TFM_HOSTNAME:-localhost}"]
    network_mode: none
```

- Reuses the game image (build `game` first) but replaces its entrypoint with `python tools/certs.py`.
- Arguments: `renew --issuer /issuer --out /certs --name <hostname>` (default `localhost`, or `$TFM_HOSTNAME`).
- `network_mode: none`: the job has no network at all; it only reads and writes files.

### Lines 70–79 — `certs` mounts

```yaml
    volumes:
      - type: bind
        source: ${TFM_CERTS:-./certs}
        target: /certs
      - type: bind
        source: ${TFM_ISSUER:-~/.tfm/ca}
        target: /issuer
        read_only: true
        bind:
          create_host_path: false
```

- `certs/` is mounted **writable** here (the job writes the new certificate).
- The signing CA (`~/.tfm/ca` by default, `$TFM_ISSUER` otherwise) is read-only and must exist.

## How it behaves at runtime

1. `docker compose up -d --build --wait` builds `tfm-assets:local` and `tfm-server:local`.
2. `assets` starts; when its healthcheck passes, `game` starts as uid 10001 with `server/` on `/data` and `certs/` on `/certs`.
3. `--wait` returns when both are healthy. The client connects to `localhost:11801` (TLS) and downloads assets from `localhost:8801`.
4. Every few days: `docker compose --profile certs run --rm certs` writes a fresh certificate; the running server notices the changed files within 30 s.

## Gotchas

- Ports are bound to `127.0.0.1` only. To expose the server on a LAN you must change the `ports` lines (and use a hostname that is in the certificate).
- On Linux, `certs/`, the issuer folder and `server/` must be accessible by uid 10001 (`sudo chown -R 10001:10001 certs DIR`); Docker Desktop on macOS/Windows maps ownership for you.
- The `certs` service has no `build:` section; it fails if `tfm-server:local` was never built.
- Behind Docker Desktop every client appears to come from the same private gateway IP; the server's per-IP limits ignore private addresses for that reason (see `README.md`, Security).
- The `TFM_ASSETS` variable means different things: compose expects the **checkout** root (`.../tfm-assets`), while the server and build tool expect its `assets` subfolder. Compose appends `/assets` itself.
