# Deployment

The cloud server runs on one Oracle Cloud (Always Free) Arm VM with k3s, deployed by Flux. The infrastructure,
host scripts and Kubernetes manifests live in [hockpond/tfm-infra](https://github.com/hockpond/tfm-infra) (README there).

## What this repo provides

- `Dockerfile` `runtime` stage: the game server image (non-root, read-only root filesystem friendly). It also ships
  `tools/certs.py` (the VM renews the 7-day game certificate with it) and `tools/maps_sync.py` (the VM imports maps
  uploaded with `tfm-infra/scripts/push-maps.sh`).
- `.github/workflows/deploy.yml` (manual): Actions -> deploy -> Run workflow on `main` builds the arm64 image, pushes it to
  GHCR and has tfm-infra pin its digest; Flux rolls it out within about a minute. A rollout restarts the process, so
  everyone reconnects (state is in memory); warn players with `/shutdown <minutes>` first.
- `compose.yaml`: local Docker runs only (`tfm-client/run.sh --docker`).

## Constraints that shaped it

- One process holds the whole game (rooms, players and Tribulle in memory) and writes one SQLite file: one replica, the
  `Recreate` strategy, the database on a local disk.
- The client speaks raw TCP on 11801: an L4 `LoadBalancer` Service with `externalTrafficPolicy: Local`, so the server
  sees players' IPs and the per-IP limits in `security.py` keep working.
- TLS for the game: the root CA stays on the home PC; the VM only gets a 90-day issuer restricted to the DNS name
  (`tools/certs.py issuer`) and renews the server certificate daily; the server reloads it without a restart.
- Assets: AIR's `URLLoader` only trusts the Windows certificate store, so HTTPS assets use Caddy with Let's Encrypt in
  front of the asset server.
