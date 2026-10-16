# pyproject.toml

**What this file does.** It only configures **Ruff**, the Python formatter and linter the project uses (`uvx ruff format && uvx ruff check`, see `README.md`). There is no `[project]` section: the server is not an installable package and has no dependencies (standard library only), so nothing else needs configuring.

## Where it fits

| Direction | File | How |
|---|---|---|
| read by | `ruff` (run by hand as `uvx ruff format` / `uvx ruff check`) | all settings below |
| applies to | every `.py` file in `server/`, `tools/`, `tests/` | |
| not used by | the Docker build, CI or the server at runtime | no workflow runs Ruff |

## Key ideas

| Term | Meaning |
|---|---|
| TOML | A simple config format: `[section]` headers and `key = value` lines. `pyproject.toml` is the standard place for Python tool settings. |
| Ruff | A fast Python linter and formatter (written in Rust). `ruff format` rewrites code style; `ruff check` reports problems. |
| `uvx` | Runs a tool from PyPI in a temporary environment without installing it into the project. |
| Lint rule codes | `E`/`W` pycodestyle errors/warnings (style), `F` Pyflakes (unused imports, undefined names...), `I` isort (import order). |
| First-party vs local-folder imports | isort groups imports: standard library, third-party, first-party (this project's packages), then local folder modules. |

## Walkthrough

### Lines 1–3 — General Ruff settings

```toml
[tool.ruff]
line-length = 120
target-version = "py39"
```

- `line-length = 120`: lines up to 120 characters (the default is 88). The formatter wraps longer lines, which is why some constant tuples in the code are split over many lines.
- `target-version = "py39"`: Ruff assumes Python 3.9 syntax, matching the README's "Python 3.9+". It will not suggest newer syntax (such as `X | Y` type unions); this is also why the code uses `Dict`, `List`, `Optional` from `typing`.

### Lines 5–6 — Formatter

```toml
[tool.ruff.format]
quote-style = "single"
```

- `quote-style = "single"`: strings use `'single quotes'`; the formatter converts double quotes when it can.

### Lines 8–9 — Lint rules

```toml
[tool.ruff.lint]
select = ["E", "W", "F", "I"]
```

- Enables pycodestyle (E, W), Pyflakes (F) and import sorting (I). Other rule families (bugbear, naming...) are off.

### Lines 11–13 — Import sorting groups

```toml
[tool.ruff.lint.isort]
known-first-party = ["server", "tools"]
known-local-folder = ["support", "test_security"]
```

- `known-first-party = ["server", "tools"]`: imports from these packages form their own group after third-party imports.
- `known-local-folder = ["support", "test_security"]`: tests import `support` (the fake client and server helpers in `tests/support.py`) and `test_security` (for `login_body`, used by `tests/test_tls.py` and `tests/test_logs.py`) as top-level modules, because tests run with `-s tests`. Declaring them keeps isort from treating them as third-party.

## How it behaves at runtime

Nothing reads this file while the server runs. A developer runs:

1. `uvx ruff format` — rewrites files to the style above (single quotes, 120 columns).
2. `uvx ruff check` — reports unused imports, wrong import order, style errors. `uvx ruff check --fix` fixes the import order automatically.

## Gotchas

- Ruff is not run in CI (`.github/workflows/*` only build and test), so formatting is a manual habit.
- Adding a new helper module under `tests/` that other tests import as a top-level module? Add it to `known-local-folder`, or `ruff check` will want to move its import.
- `.ruff_cache/` is created by Ruff and contains its own `.gitignore`, so it is not listed in the repo's `.gitignore`.
