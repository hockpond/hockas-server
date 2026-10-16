# .github/workflows/ci.yml

**What this file does.** It is the **pull-request check**. Every time a pull request is opened or updated, it calls the reusable `build.yml` workflow without pushing: the unit tests run inside the Docker `test` stage, and the arm64 runtime image is built to prove it still builds. Newer pushes to the same pull request cancel older runs.

## Where it fits

| Direction | File | How |
|---|---|---|
| triggered by | GitHub, on `pull_request` events | opened, synchronize (new commits), reopened — the defaults |
| calls | `.github/workflows/build.yml` | with no inputs, so `push` is `false` |
| passes | all repository secrets (`secrets: inherit`) | `build.yml` needs `TFM_BOT_PRIVATE_KEY` to read `tfm-assets` |

```mermaid
flowchart LR
    pr((pull request)) --> ci[ci.yml]
    ci -->|uses, push=false| build[build.yml: tests amd64 + arm64 image]
```

## Key ideas

| Term | Meaning |
|---|---|
| `pull_request` trigger | Runs the workflow for pull request activity, on the merge result of the branch and its base. |
| `concurrency` | Groups runs by a key; with `cancel-in-progress: true`, a new run in the same group cancels the running one. |
| Reusable workflow call | A job with `uses: ./.github/workflows/build.yml` runs that workflow as the job. |
| `secrets: inherit` | Gives the called workflow the same secrets the caller has. |

## Walkthrough

### Line 1 — Name

```yaml
name: ci
```

- Shown in the Actions tab and on the pull request's checks list as `ci`.

### Lines 3–4 — Trigger

```yaml
on:
  pull_request:
```

- Pull request events with the default activity types (opened, synchronize, reopened).

### Line 6 — Default permissions

```yaml
permissions: {}
```

- No token permissions unless a job grants them.

### Lines 8–10 — Concurrency

```yaml
concurrency:
  group: ci-${{ github.ref }}
  cancel-in-progress: true
```

- One group per Git ref (for pull requests, `refs/pull/<n>/merge`). A new commit cancels the still-running check of the previous one.

### Lines 12–18 — The single job

```yaml
jobs:
  build:
    permissions:
      contents: read
      packages: write
    uses: ./.github/workflows/build.yml
    secrets: inherit
```

- Job `build` grants `contents: read` (checkout) and `packages: write`, because a reusable workflow can only use permissions its caller grants and `build.yml`'s job asks for them (it only pushes when `push` is true, which never happens here).
- `uses:` runs `build.yml` from the same commit; `secrets: inherit` hands over the App private key.

## How it behaves at runtime

1. A contributor pushes to a branch with an open pull request.
2. `ci` starts (cancelling an older run for that pull request), calls `build.yml`.
3. Tests pass and the arm64 image builds → green check. Any test failure → red check and the image step does not run.

## Gotchas

- Pull requests from forks get no secrets, so the assets checkout fails there.
- There is no `push:` trigger: commits pushed directly to `main` are not checked by this workflow (the deploy workflow does run the tests again before pushing an image).
- No lint step: Ruff (`pyproject.toml`) is not run in CI.
