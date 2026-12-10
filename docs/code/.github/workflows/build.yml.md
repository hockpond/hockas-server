# .github/workflows/build.yml

**What this file does.** It is a **reusable** GitHub Actions workflow: other workflows call it rather than GitHub triggering it directly. It checks out this repo and the language files from the private `hockpond/tfm-assets` repo, runs the test suite inside the Docker `test` stage (on amd64), then builds the `runtime` image for **arm64** (the cloud VM is an Ampere A1 Arm machine). When the caller passes `push: true`, it pushes that image to the GitHub Container Registry (GHCR) and returns its exact digest reference.

## Where it fits

| Direction | File | How |
|---|---|---|
| called by | `.github/workflows/ci.yml` | on every pull request, with `push` left at `false` (test + build only) |
| called by | `.github/workflows/deploy.yml` | manual deploy from `main`, with `push: true`; uses the `ref` output |
| builds | `Dockerfile` | targets `test` and `runtime` |
| reads | `hockpond/tfm-assets` (only `assets/www.transformice.com/langues`) | the Dockerfile's `assets` build context |
| needs (repo settings) | variable `TFM_BOT_APP_ID`, secret `TFM_BOT_PRIVATE_KEY` | a GitHub App that can read `tfm-assets` |
| publishes | `ghcr.io/hockpond/tfm-server:<commit sha>` | only when `push` is true |

```mermaid
flowchart TB
    ci[ci.yml: pull_request] -->|push=false| build
    deploy[deploy.yml: manual on main] -->|push=true| build
    subgraph build[build.yml job 'build' on ubuntu-24.04]
      co[checkout tfm-server] --> tok[GitHub App token for tfm-assets]
      tok --> co2[sparse checkout tfm-assets langues]
      co2 --> qemu[QEMU arm64 + Buildx]
      qemu --> test[build target test, linux/amd64]
      test --> login[login GHCR if push]
      login --> rt[build target runtime, linux/arm64, push if asked]
      rt --> ref[output ref = image@sha256 digest]
    end
    ref --> deploy
```

## Key ideas

| Term | Meaning |
|---|---|
| GitHub Actions workflow | A YAML file in `.github/workflows/` describing jobs that run on GitHub's machines (runners). |
| `workflow_call` | Makes the workflow reusable: another workflow runs it with `uses: ./.github/workflows/build.yml`, passing `inputs` and receiving `outputs`. |
| Job / step | A job runs on one runner; steps run in order inside it. `uses:` runs a published action; `run:` runs shell commands. |
| `${{ ... }}` | Expression syntax: reads inputs, secrets, variables, step outputs. |
| `permissions` | Scopes of the automatic `GITHUB_TOKEN`. `{}` at the top means "nothing" unless a job asks. |
| Action pinned by SHA | `actions/checkout@3d3c...` refers to one exact commit, so a moved tag cannot inject code; the comment says which version it is. |
| GitHub App token | A short-lived token minted from an App's private key, limited to the listed repositories and permissions. Used here to read another private repo. |
| QEMU / Buildx | QEMU emulates other CPU types; Buildx is Docker's BuildKit front end. Together they build arm64 images on an x86 runner. |
| GHCR | GitHub Container Registry (`ghcr.io`), where images are stored. |
| Digest | `sha256:...` hash identifying the exact pushed image; deploying by digest guarantees the same bytes. |
| GHA cache | BuildKit can store layer caches in GitHub Actions' cache service (`type=gha`), keyed by `scope`. |

## Walkthrough

### Lines 1–2 — Description and name

```yaml
# Reusable: tests (amd64) + the arm64 runtime image; pushes it to GHCR only when `push` is true.
name: build
```

- The comment sums up the job: tests on amd64, the runtime image for arm64, push only on request.
- `name` is what the Actions UI shows.

### Lines 4–9 — Trigger and input

```yaml
on:
  workflow_call:
    inputs:
      push:
        type: boolean
        default: false
```

- Only runs when called by another workflow.
- One boolean input `push`, default `false`.

### Lines 10–13 — Output

```yaml
    outputs:
      ref:
        description: ghcr.io/hockpond/tfm-server@sha256:... (empty when not pushed)
        value: ${{ jobs.build.outputs.ref }}
```

- `ref`: the pushed image as `ghcr.io/hockpond/tfm-server@sha256:...`, taken from the job's output; empty when nothing was pushed.

### Line 15 — Default permissions

```yaml
permissions: {}
```

- No token permissions by default (least privilege); the job grants itself only what it needs.

### Lines 17–18 — Image name

```yaml
env:
  IMAGE: ghcr.io/hockpond/tfm-server
```

- The registry path, reused for the tag and the output.

### Lines 20–27 — Job definition

```yaml
jobs:
  build:
    runs-on: ubuntu-24.04
    permissions:
      contents: read
      packages: write
    outputs:
      ref: ${{ steps.ref.outputs.ref }}
```

- Runs on GitHub's Ubuntu 24.04 runner.
- Token permissions: read the repo contents, write packages (needed to push to GHCR).
- Exposes the `ref` step output as the job output.

### Lines 28–31 — Check out this repo

```yaml
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
```

- `persist-credentials: false`: do not leave the token in `.git/config` for later steps; nothing here needs to push to Git.

### Lines 32–40 — Token for the private assets repo

```yaml
      # The image ships the language files from tfm-assets main (Dockerfile build context "assets").
      - id: assets-token
        uses: actions/create-github-app-token@64ab729a6294000f5aa4a4bc0b73d1f32bc45510 # v3.3.0
        with:
          app-id: ${{ vars.TFM_BOT_APP_ID }}
          private-key: ${{ secrets.TFM_BOT_PRIVATE_KEY }}
          owner: hockpond
          repositories: tfm-assets
          permission-contents: read
```

- Mints a GitHub App token for owner `hockpond`, limited to the `tfm-assets` repository with read-only contents permission. App id comes from a repository variable, the private key from a secret.

### Lines 41–47 — Sparse checkout of the language files

```yaml
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          repository: hockpond/tfm-assets
          token: ${{ steps.assets-token.outputs.token }}
          path: tfm-assets
          sparse-checkout: assets/www.transformice.com/langues
          persist-credentials: false
```

- Checks out `hockpond/tfm-assets` into `tfm-assets/` with that token, but only the `assets/www.transformice.com/langues` folder (sparse checkout), which is all the Dockerfile copies.

### Lines 48–51 — Emulation and builder

```yaml
      - uses: docker/setup-qemu-action@99012661954931238ded8c8b007157a8430204e1 # v4.4.0
        with:
          platforms: arm64
      - uses: docker/setup-buildx-action@f87e5991a6d7451dcb8d9637bfbc97413f497069 # v4.4.1
```

- Installs QEMU for arm64 so the runner can build arm64 images, then sets up Buildx.

### Lines 52–60 — Run the tests

```yaml
      - name: Tests
        uses: docker/build-push-action@c3c9e263c25d99ce0380d002d59b67737d91b0dc # v7.4.0
        with:
          context: .
          target: test
          build-contexts: assets=tfm-assets/assets
          platforms: linux/amd64
          cache-from: type=gha,scope=test
          cache-to: type=gha,mode=max,scope=test
```

- Builds the Dockerfile's `test` stage for `linux/amd64` (native, so fast). The stage runs `python -m unittest discover -s tests`; a failure fails the job.
- `build-contexts: assets=tfm-assets/assets` provides the named context.
- Layer cache read from and written to GHA cache scope `test` (`mode=max` caches all intermediate layers).
- Nothing is pushed or loaded; the build only has to succeed.

### Lines 61–67 — Log in to GHCR

```yaml
      - name: Log in to GHCR
        if: inputs.push
        uses: docker/login-action@dbcb813823bdd20940b903addbd779551569679f # v4.6.0
        with:
          registry: ghcr.io
          username: ${{ github.actor }}
          password: ${{ secrets.GITHUB_TOKEN }}
```

- Only when `push` is true. Uses the workflow's own `GITHUB_TOKEN` (which has `packages: write`) as the password.

### Lines 68–71 — Build the runtime image (comment and step header)

```yaml
      # The VM is an Ampere A1 (arm64). One platform, no attestation manifests: one GHCR version per build.
      - name: Build (arm64)
        id: build
        uses: docker/build-push-action@c3c9e263c25d99ce0380d002d59b67737d91b0dc # v7.4.0
```

- The comment explains the choices below: arm64 only, and no attestation manifests so each build creates exactly one package version in GHCR.

### Lines 72–85 — Runtime build settings

```yaml
        with:
          context: .
          target: runtime
          build-contexts: assets=tfm-assets/assets
          platforms: linux/arm64
          push: ${{ inputs.push }}
          provenance: false
          sbom: false
          tags: ${{ env.IMAGE }}:${{ github.sha }}
          labels: |
            org.opencontainers.image.source=https://github.com/${{ github.repository }}
            org.opencontainers.image.revision=${{ github.sha }}
          cache-from: type=gha,scope=arm64
          cache-to: type=gha,mode=max,scope=arm64
```

- Target `runtime`, same `assets` context, platform `linux/arm64` (emulated).
- `push` follows the input.
- `provenance: false`, `sbom: false`: no extra attestation manifests (provenance = build metadata, SBOM = software bill of materials).
- Tag: the commit SHA, so every image is traceable to its source.
- OCI labels link the image to the GitHub repo and commit.
- Separate cache scope `arm64`.

### Lines 86–90 — Compute the output reference

```yaml
      - id: ref
        if: inputs.push
        env:
          DIGEST: ${{ steps.build.outputs.digest }}
        run: echo "ref=$IMAGE@$DIGEST" >> "$GITHUB_OUTPUT"
```

- Only when pushing. Reads the digest from the build step's outputs through an environment variable (safer than inlining `${{ }}` into the script) and appends `ref=ghcr.io/hockpond/tfm-server@sha256:...` to the special `$GITHUB_OUTPUT` file, which sets the step output.

## How it behaves at runtime

On a pull request (`ci.yml`):

1. Checkout, App token, sparse checkout of the language files, QEMU and Buildx.
2. The `test` stage builds and runs all unit tests on amd64.
3. The arm64 runtime image builds (proving it still builds) but is not pushed; GHCR login and the `ref` step are skipped.

On a deploy (`deploy.yml`, `push: true`): same, plus login, push of `ghcr.io/hockpond/tfm-server:<sha>`, and the output `ref` with the digest that `deploy.yml` hands to `tfm-infra`.

## Gotchas

- The workflow needs `TFM_BOT_APP_ID` and `TFM_BOT_PRIVATE_KEY`; pull requests from forks do not receive secrets, so their runs fail at the token step.
- Tests run on amd64 only; the arm64 image is built but its tests are not executed on arm64.
- The arm64 build is emulated and therefore slower; the GHA cache keeps it reasonable.
- The caller must grant `contents: read` and `packages: write` (both callers do); a reusable workflow cannot get more permissions than its caller.
- Bumping an action means updating the pinned SHA and its version comment together.
