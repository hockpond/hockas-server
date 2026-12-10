# .github/workflows/deploy.yml

**What this file does.** It is the **manual deploy** to the cloud server. Started by hand from the Actions tab on `main`, it refuses any other branch, calls `build.yml` with `push: true` (tests, then the arm64 image pushed to GHCR), and then opens a pull request in the separate `hockpond/tfm-infra` repo that pins the new image digest. A GitHub App merges that pull request once `tfm-infra`'s own checks pass, and Flux (a tool that syncs a Kubernetes cluster from Git) rolls it out on the VM. Finally it deletes old image versions from GHCR, keeping the last five.

## Where it fits

| Direction | File | How |
|---|---|---|
| triggered by | a person, Actions → deploy → Run workflow | `workflow_dispatch` |
| calls | `.github/workflows/build.yml` | `push: true`; reads its `ref` output |
| runs | `scripts/deploy-pr.sh` in the `hockpond/tfm-infra` repo | not in this repo; arguments `tfm-server <image ref> <commit sha>` |
| needs | variable `TFM_BOT_APP_ID`, secret `TFM_BOT_PRIVATE_KEY` | the `hockpond-tfm-bot` GitHub App |
| documented in | `docs/deployment.md` | rollout restarts the process; warn players with `/shutdown <minutes>` first |

```mermaid
flowchart LR
    person((Run workflow on main)) --> mainonly[job main-only]
    mainonly --> build[job build: build.yml push=true]
    build -->|ref = image@sha256| deploy[job deploy: deploy-pr.sh in tfm-infra]
    deploy -->|PR auto-merged after checks| infra[(tfm-infra main)]
    infra -->|Flux| vm[k3s on the Arm VM]
    deploy --> cleanup[job cleanup: keep last 5 GHCR versions]
```

## Key ideas

| Term | Meaning |
|---|---|
| `workflow_dispatch` | A manual trigger: a "Run workflow" button, with a branch selector. |
| `needs` | Job ordering: a job waits for the listed jobs and is skipped if one fails. |
| `concurrency` without cancel | Runs in the same group queue up instead of overlapping or cancelling each other. |
| Pinning by digest | The infra repo refers to `image@sha256:...`, so exactly the tested bytes are deployed. |
| GitOps / Flux | The cluster's desired state lives in Git (`tfm-infra`); Flux applies changes it sees there. |
| `::error::` | A workflow command: a line starting with it is shown as an error annotation in the run. |

## Walkthrough

### Lines 1–3 — Description and name

```yaml
# Manual: Actions -> deploy -> Run workflow (main). Builds and pushes the image, pins its digest in tfm-infra
# through a PR the hockpond-tfm-bot App merges once tfm-infra's checks pass, then prunes old GHCR versions.
name: deploy
```

- How to start it and what it does end to end: build and push, pin the digest via an auto-merged pull request in `tfm-infra`, prune old images.

### Lines 5–6 — Trigger

```yaml
on:
  workflow_dispatch:
```

- Manual only, no inputs.

### Line 8 — Default permissions

```yaml
permissions: {}
```

- Nothing unless a job asks.

### Lines 10–12 — Concurrency

```yaml
concurrency:
  group: deploy
  cancel-in-progress: false
```

- All deploys share the group `deploy`; a second deploy waits for the first instead of cancelling it (a half-done deploy could leave an image pushed but not pinned).

### Lines 14–22 — Job `main-only`

```yaml
jobs:
  main-only:
    runs-on: ubuntu-24.04
    steps:
      - name: Deploys come from main
        if: github.ref != 'refs/heads/main'
        run: |
          echo "::error::deploy runs only on main (got $GITHUB_REF)"
          exit 1
```

- `workflow_dispatch` lets you pick any branch, so this guard fails the run unless `github.ref` is `refs/heads/main`. `$GITHUB_REF` is the same value read from the environment.
- No permissions block is needed; it only echoes.

### Lines 24–32 — Job `build`

```yaml
  build:
    needs: main-only
    permissions:
      contents: read
      packages: write
    uses: ./.github/workflows/build.yml
    with:
      push: true
    secrets: inherit
```

- Runs after the guard. Grants `contents: read` and `packages: write` and calls `build.yml` with `push: true`, passing all secrets. Its `ref` output is the pushed image digest.

### Lines 34–38 — Job `deploy` header

```yaml
  deploy:
    needs: build
    runs-on: ubuntu-24.04
    permissions: {}
    steps:
```

- Runs after `build`. `permissions: {}`: it needs no `GITHUB_TOKEN` scopes for this repo, because it works on `tfm-infra` with an App token.

### Lines 39–49 — GitHub App token for `tfm-infra`

```yaml
      - id: app
        uses: actions/create-github-app-token@64ab729a6294000f5aa4a4bc0b73d1f32bc45510 # v3.3.0
        with:
          app-id: ${{ vars.TFM_BOT_APP_ID }}
          private-key: ${{ secrets.TFM_BOT_PRIVATE_KEY }}
          owner: hockpond
          repositories: tfm-infra
          permission-contents: write
          permission-pull-requests: write
          permission-checks: read
          permission-statuses: read
```

- Mints a token for `hockpond/tfm-infra` able to write contents (push a branch), write pull requests (open/merge), and read checks and statuses (wait for CI before merging).

### Lines 50–53 — Check out `tfm-infra`

```yaml
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          repository: hockpond/tfm-infra
          token: ${{ steps.app.outputs.token }}
```

- Checks out the infra repo with that token (credentials are kept, since the script pushes a branch).

### Lines 54–60 — Open the pinning pull request

```yaml
      - name: Pin the image in tfm-infra (auto-merged PR)
        env:
          GH_TOKEN: ${{ steps.app.outputs.token }}
          APP_SLUG: ${{ steps.app.outputs.app-slug }}
          REF: ${{ needs.build.outputs.ref }}
          SHA: ${{ github.sha }}
        run: scripts/deploy-pr.sh tfm-server "$REF" "$SHA"
```

- Runs `scripts/deploy-pr.sh tfm-server "$REF" "$SHA"` from the infra checkout.
- Inputs are passed as environment variables: `GH_TOKEN` (used by the `gh` CLI), the App slug (to identify the bot), the image reference from `build`, and the commit SHA.
- What the script does exactly lives in `tfm-infra`; per the header comment, the App merges the pull request once `tfm-infra`'s checks pass.

### Lines 62–67 — Job `cleanup` header

```yaml
  cleanup:
    needs: deploy
    runs-on: ubuntu-24.04
    permissions:
      packages: write
    steps:
```

- Runs after a successful `deploy`, with `packages: write` to delete package versions.

### Lines 68–73 — Prune old images

```yaml
      # GHCR private storage is 500 MB on GitHub Free: keep the last 5 builds (rollback range).
      - uses: actions/delete-package-versions@e5bc658cc4c965c472efe991f8beea3981499c55 # v5.0.0
        with:
          package-name: tfm-server
          package-type: container
          min-versions-to-keep: 5
```

- The comment explains why: private GHCR storage on GitHub Free is 500 MB. Keeping the 5 newest versions leaves a rollback range.
- `delete-package-versions` removes all but the newest 5 versions of the container package `tfm-server`.

## How it behaves at runtime

1. Someone clicks Run workflow on `main`.
2. `main-only` passes; `build` runs the tests, builds the arm64 image, pushes `ghcr.io/hockpond/tfm-server:<sha>` and returns `ghcr.io/hockpond/tfm-server@sha256:<digest>`.
3. `deploy` opens a pull request in `tfm-infra` that pins that digest; the bot merges it after the infra checks.
4. Flux applies it (about a minute per `docs/deployment.md`); the game process restarts, so all players reconnect.
5. `cleanup` deletes all but the five newest image versions.

## Gotchas

- Deploying restarts the only game process: all in-memory state (rooms, rounds) is lost. Warn players with `/shutdown <minutes>` first.
- Running it from another branch fails on purpose at `main-only`.
- `cleanup` runs only if `deploy` succeeded; failed deploys leave extra versions until the next successful one.
- Rolling back further than 5 builds is impossible from GHCR alone; rebuild the old commit instead.
- Any change to `scripts/deploy-pr.sh`'s arguments must be made in both repositories together.
