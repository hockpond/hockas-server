# Deployment: Docker on one VM, not Kubernetes

Decision for running the servers in the cloud for a group of friends. Nothing here has been created yet: every cloud
resource below is a plan to review first.

## Why not Kubernetes

| Fact (checked in the code) | Consequence on Kubernetes |
|---|---|
| One process holds the whole game: rooms, players, Tribulle channels live in memory (`World`), accounts and maps in one SQLite file written by that process. | It cannot scale out. A second replica is a second, empty world, and two writers on one SQLite file over a network volume corrupt it. So: 1 replica, a `ReadWriteOnce` PVC and the `Recreate` strategy. |
| Every restart drops every connection (state is in memory). | A rollout disconnects everyone, exactly like `docker compose up -d`. Kubernetes adds no availability here. |
| The client speaks raw TCP (AIR `Socket` on 11801), not HTTP or WebSocket. | It needs a `LoadBalancer` Service (L4). With the default `externalTrafficPolicy: Cluster` the server sees node IPs and the per-IP limits (`security.py`) stop working, so it must be `Local`. Cloud Run is out: it only accepts HTTP(S), WebSocket and gRPC. |
| The container hardening is already in `compose.yaml`: non-root, read-only root filesystem, all capabilities dropped, `no-new-privileges`, digest-pinned base image. | Kubernetes would only re-express it (`securityContext`), while adding a control plane, node upgrades, an ingress or L4 load balancer, cert-manager and NetworkPolicies to run and patch. |

Revisit Kubernetes only if the game is split into several shards (rooms on different processes), the database moves
to Postgres, or there are many independent services.

## Recommended setup

One small Compute Engine VM running the existing `compose.yaml`.

- **OS**: Debian 13 with Docker Engine and the Compose plugin from Docker's apt repository. Container-Optimized OS
  ships Docker but not Compose (it has to run from a container) and has a read-only root, so it is more work for no gain
  here.
- **Region**: close to the players (e.g. `southamerica-east1` for Brazil). The always-free `e2-micro` only exists in a
  few US regions, so expect to pay for a small VM elsewhere.
- **Network**: one static external IP and a DNS name (the client connects by name, see TLS). Firewall: only TCP 11801
  (game) and 443 (assets, once on HTTPS) from the internet. No public SSH: use `gcloud compute ssh --tunnel-through-iap`.
- **Ports**: `compose.yaml` publishes on 127.0.0.1 only. The VM gets a small override file that publishes 11801 on the
  external interface. On a Linux host Docker publishes ports with iptables DNAT, so the container sees the real client
  address and the per-IP limits work (unlike Docker Desktop, where everything arrives from 172.17.0.1). Check it after
  the first deploy: the audit log lines must show the players' public IPs.
- **Data**: `server/accounts.db` on a separate persistent disk mounted on the VM and bind-mounted as today (`/data`).
- **Backups**:
  - Litestream as a third container, replicating the database continuously to a Cloud Storage bucket. It switches the
    file to WAL mode itself; the server's connections already wait 5 s on a lock (Python's `sqlite3` default timeout),
    which is what Litestream needs.
  - Plus a daily snapshot schedule on the data disk. Test a restore once before relying on either.
- **TLS (game)**: the root CA stays on the home PC. The VM only gets a 90-day issuer restricted to the game's DNS name
  (`tools/certs.py issuer`), and a systemd timer runs the `certs` compose service daily to renew the 7-day server
  certificate. The server reloads it without a restart, and players never need a new client (only the root is
  pinned). Renew the issuer from the PC before its 90 days run out.
- **Assets**: AIR's `URLLoader` only trusts the Windows certificate store, so HTTPS for assets needs a public
  certificate: a reverse proxy (e.g. Caddy with Let's Encrypt) on 443 in front of the asset container. Until then
  assets stay on HTTP; they are the public game files.
- **Updates**: warn players with `/shutdown <minutes>`, then `docker compose pull && docker compose up -d`.

## Identity and permissions (no service account keys)

- **VM**: an attached, dedicated service account. Workloads get short-lived tokens from the metadata server; there is
  never a key file. Roles, each on the single resource it needs:
  - Storage object read/write on the backup bucket only (bucket-level IAM, not project-wide).
  - Artifact Registry reader on the image repository only.
  - Log and metric writer.
- **GitHub Actions**: Workload Identity Federation. The pool's provider only accepts tokens for
  `repository == 'hockpond/tfm-server'` and the `main` branch, and the Actions principal gets Artifact Registry writer on
  that one repository. Actions only pushes images. The VM pulls them, so CI needs no SSH or Compute permissions.
- **Humans**: SSH through IAP with OS Login, granted per person.

## Plan (to approve before anything is created)

1. Project, budget alert, and the APIs: Compute Engine, Artifact Registry, Cloud Storage, IAM Credentials.
2. VM service account and its three role bindings; backup bucket with versioning and a retention period.
3. Static IP, DNS record, firewall rules (11801, later 443; IAP range for SSH).
4. VM (Debian 13) with the data disk, the snapshot schedule and Docker.
5. Issuer for the DNS name from the PC, copied to the VM; renewal timer; client built with
   `TFM_GAME_HOST=<name> ./build.sh` (tfm-client). The client still loads assets from 127.0.0.1:8801: a build option
   for the asset URL is still to be added.
6. Workload Identity pool/provider and the CI workflow that builds and pushes images.
7. First deploy, then check: real client IPs in the audit log, a TLS handshake from a friend's client, a restore of a
   backup.
