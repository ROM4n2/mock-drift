# mock-drift

[![CI](https://github.com/ROM4n2/mock-drift/actions/workflows/ci.yml/badge.svg)](https://github.com/ROM4n2/mock-drift/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/mock-drift.svg)](https://pypi.org/project/mock-drift/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://pypi.org/project/mock-drift/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://github.com/ROM4n2/mock-drift/blob/main/LICENSE)
[![Dependencies: zero](https://img.shields.io/badge/dependencies-zero-brightgreen.svg)](https://github.com/ROM4n2/mock-drift/blob/main/pyproject.toml)

Zero-dependency AST gate that catches stale `monkeypatch.setattr`, `unittest.mock.patch` / `patch.object`, and `pytest-mock` `mocker.patch` / `mocker.patch.object` sites where the patched symbol is no longer referenced in the target production module (and is not a self-owned `__all__` export).

## Quick Start

Try it immediately with zero installation:

```bash
uvx mock-drift --target your_package
```

Or install from PyPI (requires Python 3.11+, zero runtime dependencies):

```bash
pip install mock-drift
```

Or add it as a `pre-commit` hook in `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/ROM4n2/mock-drift
    rev: v0.2.0
    hooks:
      - id: mock-drift
```

> The hook sets `pass_filenames: false` so edits touching only production modules still trigger a full scan of your tests.

## Why? (Before / After)

Suppose `src/mypkg/client.py` switches from `httpx.get(...)` to `httpx.stream(...)`, while an existing test still patches `"get"`:

```python
# src/mypkg/client.py (after refactor)
import httpx

def fetch(url: str) -> object:
    with httpx.stream("GET", url) as resp:
        return resp
```

```python
# tests/test_client.py (stale monkeypatch)
from mypkg import client

def test_fetch(monkeypatch):
    monkeypatch.setattr(client.httpx, "get", lambda url: "fake")
```

- **Before (`pytest` alone)**: `monkeypatch.setattr(client.httpx, "get", ...)` succeeds silently without raising `AttributeError` because `httpx.get` still exists on `httpx`. The patch becomes a no-op ("false green") while real calls bypass the mock.
- **After (`mock-drift`)**: Statically cross-checks test patches against `src/mypkg/client.py` and fails immediately:

```text
$ mock-drift --target mypkg
tests/test_client.py:4 | get | mypkg.client | obj='client.httpx'
[mock-drift] Scanned 1 Python file(s); 1 production patch site(s); 1 drift candidate(s) (0 exempt, 1 violation(s)).
[mock-drift] FAIL: 1 unexempted mock-drift violation(s) (patched symbol is neither referenced nor a self-owned __all__ export in target module).
# exit code: 1
```

## Configuration (`pyproject.toml`)

```toml
[tool.mock-drift]
targets = ["mypkg"]
# Optional defaults:
test-paths = ["tests"]
src-roots = [".", "src"]
exclude = ["**/__pycache__/**"]
suppression-marker = "mock-drift-ok:"
```

## CLI Usage

```bash
# Scan configured test paths using [tool.mock-drift] in pyproject.toml
mock-drift

# Override targets / layout via CLI flags
mock-drift --target mypkg --src-root src --tests-dir tests

# Scan specific files or directories (manual incremental check)
mock-drift tests/test_api.py tests/unit/

# Report findings without failing the build (exits 0; env/config errors still exit 2)
mock-drift --report-only

# Print installed package version
mock-drift --version
```

## Inline Exemptions

Place `# mock-drift-ok: <reason>` on the patch call / `@patch(...)` decorator line or the line immediately above it. Empty reasons are rejected and still fail the check.

```python
# mock-drift-ok: looked up dynamically via importlib registry
monkeypatch.setattr(mod.plugin, "legacy_hook", fake_hook)

@patch("mypkg.client.legacy_hook")  # mock-drift-ok: consumed lazily via module attribute
def test_legacy(mock_hook):
    ...
```

## Exit Codes

- `0`: Clean pass (or `--report-only` with valid configuration/environment).
- `1`: One or more unexempted mock-drift violations found.
- `2`: Environment, configuration, or syntax error (missing `targets`, missing test paths, unreadable file, invalid TOML, or `SyntaxError`).

## Known Scope & Roadmap

### v0.2 Scope

- **Supported patch call sites** (decorators `@...`, `with ...:` context managers, plain calls, and positional or keyword `target=` / `attribute=` / `name=` arguments):
  - `monkeypatch.setattr(<obj>, "<symbol>", ...)` and 2-argument dotted-string `monkeypatch.setattr("pkg.mod.sym", value, ...)`.
  - `unittest.mock.patch("pkg.mod.sym", ...)` / `mock.patch(...)` / `patch(...)` and `patch.object(obj, "sym", ...)` (matched strictly when bound via standard `unittest` / `unittest.mock` imports, avoiding false positives on custom functions named `patch`).
  - `pytest-mock` `mocker.patch("pkg.mod.sym", ...)` and `mocker.patch.object(obj, "sym", ...)` (conventional `mocker` fixture name).
- **Dotted-string false-positive protection:**
  - Splits literal dotted paths against `targets` and `src-roots` to match the longest reachable production module (`.py` or `/__init__.py`); non-target paths are ignored.
  - **Depth = 1 (`"<prod_mod>.<sym>"`)**: runs the same module AST reference + self-owned `__all__` export check as object-addressed `monkeypatch.setattr`.
  - **Depth >= 2 (`"<prod_mod>.<ClassOrObj>.<attr>"`)**: validates only that `<ClassOrObj>` is defined or referenced in `<prod_mod>`, without inferring cross-class inheritance chains on `<attr>`.
- **Dynamic-creation opt-ins skipped by default:** calls explicitly declaring `create=True` (`patch` / `patch.object` / `mocker.patch` / `mocker.patch.object`) or `raising=False` (`monkeypatch.setattr`) are skipped to avoid false positives on intentional dynamic attribute creation.
- Enforces non-empty `# mock-drift-ok: <reason>` inline exemptions (same line or line above, including `@patch(...)` decorators) and deterministic `0`/`1`/`2` exit codes.
- Pure Python standard library (`>=3.11`) with zero runtime dependencies.
- **Intentional exclusions (to avoid false positives):** dynamic symbol names (`setattr(obj, name_var, ...)`), dynamic string targets (f-strings, string concatenation), `patch.dict`, `patch.multiple`, local variable reassignments (`m = mod; monkeypatch.setattr(m, ...)`), relative imports, and `import *`.

### Roadmap (v0.3+)

- Optional machine-readable output formats (e.g., JSON / SARIF) for CI annotations.
- Optional cross-module consumer analysis for module-level definitions patched from downstream callers.
