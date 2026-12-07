# mock-drift

Zero-dependency AST gate that catches stale `monkeypatch.setattr(<obj>, "<symbol>", ...)` sites where the patched symbol is no longer referenced in the target production module (and is not a self-owned `__all__` export).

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
    ...
```

- **Before (`pytest` alone)**: `monkeypatch.setattr(client.httpx, "get", ...)` succeeds silently without raising `AttributeError`, because `httpx.get` still exists. The patch becomes a silent no-op ("false green") until real network calls leak out.
- **After (`mock-drift`)**: Statically cross-checks test patches against `mypkg/client.py` and fails immediately before runtime:

```text
tests/test_client.py:4 | get | mypkg.client | obj='client.httpx'
[mock-drift] Scanned 1 Python file(s); 1 production patch site(s); 1 drift candidate(s) (0 exempt, 1 violation(s)).
[mock-drift] FAIL: 1 unexempted mock-drift violation(s) (patched symbol is neither referenced nor a self-owned __all__ export in target module).
```

## Installation

```bash
pip install mock-drift
```

Requires Python 3.11+ (pure standard library, zero runtime dependencies).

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
```

## Inline Exemptions

Place `# mock-drift-ok: <reason>` on the `monkeypatch.setattr(...)` call line or the line immediately above it. Empty reasons are rejected and still fail the check.

```python
# mock-drift-ok: looked up dynamically via importlib registry
monkeypatch.setattr(mod.plugin, "legacy_hook", fake_hook)
```

## Pre-commit Hook

```yaml
repos:
  - repo: https://github.com/ROM4n2/mock-drift
    rev: v0.1.0
    hooks:
      - id: mock-drift
```

Note: The hook sets `pass_filenames: false` so changes in production modules alone also trigger a full scan of your tests.

## Exit Codes

- `0`: Clean pass (or `--report-only` with valid configuration/environment).
- `1`: One or more unexempted mock-drift violations found.
- `2`: Environment, configuration, or syntax error (missing `targets`, missing test paths, unreadable file, invalid TOML, or `SyntaxError`).

## v0.1 Scope

- Detects `monkeypatch.setattr(<obj>, "<symbol>", ...)` where `<obj>` resolves via static `import` / `from ... import` chains.
- Skips dynamic symbol names, local variable reassignments, relative imports, `import *`, and dotted-string first arguments (`monkeypatch.setattr("pkg.mod.sym", ...)`).
- `unittest.mock.patch` / `pytest-mock` support is planned for v0.2.
