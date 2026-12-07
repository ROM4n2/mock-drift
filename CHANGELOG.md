# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [v0.2.0] - 2026-12-07

### Added
- Static AST detection for `unittest.mock.patch`, `patch.object`, and `pytest-mock`'s `mocker.patch` / `mocker.patch.object` across decorators, context managers, plain calls, and positional or keyword `target=` / `attribute=` / `name=` arguments.
- Two-argument dotted-string form: `monkeypatch.setattr("pkg.mod.sym", value)`.
- `mock-drift --version`, backed by `importlib.metadata`.

### Changed
- Dotted-path resolution is false-positive-safe: depth 1 checks the full module reference and self-owned `__all__` exports; depth >= 2 validates only the top-level module symbol, without guessing class inheritance chains.
- Explicit dynamic-creation sites (`create=True` for patch APIs, `raising=False` for `monkeypatch.setattr`) are consistently skipped.

### Breaking Changes
- None.

### Known Limitations
- Dynamic symbol names, f-string / concatenated target strings, `patch.dict`, `patch.multiple`, local variable reassignments, relative imports, and `import *` remain intentionally excluded to avoid false positives.
- Cross-module consumer analysis for module-level definitions patched from downstream callers is still optional / roadmap scope.

### Rollback Procedure
1. **Artifact**: `pip install mock-drift==0.1.0` or `uvx mock-drift@0.1.0`. PyPI does not permit re-uploading a version; ship any fix as the next patch release.
2. **Data**: N/A — the tool has no persistent data or cache format.
3. **Schema**: N/A — no database involved.
4. **Config / Channel**: No config or channel change; `v0.2.0` is a consumed tag and must not be deleted or re-cut.

## [v0.1.0] - 2026-12-07

### Added
- Initial `mock-drift` AST gate detecting stale `monkeypatch.setattr` targets against production Python modules.
- Zero runtime dependencies, Python 3.11+, deterministic `0` / `1` / `2` exit codes.
- Non-empty `# mock-drift-ok: <reason>` inline exemptions.
- GitHub Actions CI matrix (2 OS x 3 Python versions) and tag-triggered PyPI publishing via OIDC trusted publishing.

### Breaking Changes
- None.

### Known Limitations
- Only `monkeypatch.setattr` object-addressed call sites are covered; `unittest.mock.patch` / `pytest-mock` support arrived in v0.2.0.

[v0.2.0]: https://github.com/ROM4n2/mock-drift/compare/v0.1.0...v0.2.0
[v0.1.0]: https://github.com/ROM4n2/mock-drift/releases/tag/v0.1.0
