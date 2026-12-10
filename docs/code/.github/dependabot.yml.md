# .github/dependabot.yml

**What this file does.** It tells GitHub's Dependabot bot to check, once a week, whether the two kinds of pinned dependencies in this repo have newer versions. When one does, Dependabot opens a pull request that bumps it. The server itself has no Python dependencies (stdlib only), so these are the only things that can go stale.

## Where it fits

| Watches | Where the pin lives |
|---|---|
| `docker` | `Dockerfile` (`ARG PYTHON_IMAGE=python:3.14-slim@sha256:...`) |
| `github-actions` | `.github/workflows/*.yml` (`uses: actions/checkout@<sha> # v7.0.1`, ...) |

```mermaid
flowchart LR
    Bot[Dependabot, weekly] -->|new python image digest| PR1[PR bumping Dockerfile]
    Bot -->|new action release| PR2[PR bumping workflows]
    PR1 & PR2 --> CI[ci.yml runs the tests on the PR]
```

## Key ideas

| Term | Meaning |
|---|---|
| Dependabot | A GitHub service that reads this file and opens update PRs by itself. |
| Package ecosystem | The kind of dependency to scan (`docker`, `github-actions`, `pip`, `npm`, ...). |
| Digest pin | `image@sha256:...` names one exact image build, so builds are reproducible; Dependabot updates the tag and digest together. |

## Walkthrough

### Lines 1–2 — format version and list

```yaml
version: 2
updates:
```

- `version: 2` is the only config format GitHub accepts today.
- `updates:` starts the list of things to watch; each `-` item below is one ecosystem.

### Lines 3–6 — Docker base image

```yaml
  - package-ecosystem: docker
    directory: /
    schedule:
      interval: weekly
```

- `package-ecosystem: docker`: scan Dockerfiles for `FROM` images and image `ARG`s.
- `directory: /`: look for the `Dockerfile` at the repo root.
- `schedule: interval: weekly`: check once a week, not every day, to keep PR noise low.

### Lines 7–10 — GitHub Actions

```yaml
  - package-ecosystem: github-actions
    directory: /
    schedule:
      interval: weekly
```

- `package-ecosystem: github-actions`: scan the `uses:` lines of the workflows.
- `directory: /`: for this ecosystem, `/` means "the workflows in `.github/workflows`".
- `interval: weekly`: same cadence as Docker.

## How it behaves at runtime

1. Once a week GitHub runs Dependabot on the default branch.
2. If `python:3.14-slim` has a newer digest, or an action has a newer release, it opens a PR changing the pin (and the `# vX.Y.Z` comment).
3. That PR runs `ci.yml` like any other PR, so the tests prove the bump is safe before you merge.

## Gotchas

- There is no `pip` entry because the server has no third-party Python packages. Adding one would do nothing.
- Dependabot only opens PRs; nothing is merged automatically by this file.
- Bumping the Python image changes the interpreter used in the test stage and in production at the same time.
