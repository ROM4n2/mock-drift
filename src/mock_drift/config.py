"""Configuration loading and validation for mock-drift."""

from __future__ import annotations

import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_TEST_PATHS: tuple[str, ...] = ("tests",)
DEFAULT_SRC_ROOTS: tuple[str, ...] = (".", "src")
DEFAULT_EXCLUDE: tuple[str, ...] = ("**/__pycache__/**",)
DEFAULT_SUPPRESSION_MARKER: str = "mock-drift-ok:"

_ALLOWED_TOML_KEYS: frozenset[str] = frozenset(
    {
        "targets",
        "test-paths",
        "src-roots",
        "exclude",
        "suppression-marker",
        "report-only",
    }
)

_COPYABLE_CONFIG_SNIPPET = """[tool.mock-drift]
targets = ["your_package"]
# Optional defaults:
# test-paths = ["tests"]
# src-roots = [".", "src"]
# exclude = ["**/__pycache__/**"]
# suppression-marker = "mock-drift-ok:\""""


class ScanEnvironmentError(RuntimeError):
    """Unusable scan environment or invalid configuration (CLI exit code 2)."""


@dataclass(frozen=True)
class MockDriftConfig:
    """Effective runtime configuration for a mock-drift scan."""

    targets: tuple[str, ...]
    test_paths: tuple[str, ...] = DEFAULT_TEST_PATHS
    src_roots: tuple[str, ...] = DEFAULT_SRC_ROOTS
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE
    suppression_marker: str = DEFAULT_SUPPRESSION_MARKER
    report_only: bool = False


def discover_root(start: Path | None = None) -> Path:
    """Return the nearest ancestor containing pyproject.toml, or `start` (default CWD)."""
    origin = (Path.cwd() if start is None else start).resolve()
    for candidate in (origin, *origin.parents):
        if (candidate / "pyproject.toml").is_file():
            return candidate
    return origin


def _parse_str_list(raw: object, key: str, source: Path) -> tuple[str, ...]:
    if not isinstance(raw, list) or any(
        not isinstance(item, str) or not item.strip() for item in raw
    ):
        raise ScanEnvironmentError(
            f"Invalid [tool.mock-drift].{key} in {source}: expected a list of non-empty strings."
        )
    return tuple(item.strip() for item in raw)


def _split_targets(raw: Sequence[str]) -> tuple[str, ...]:
    items: list[str] = []
    for entry in raw:
        for part in entry.split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in items:
                items.append(cleaned)
    return tuple(items)


def load_pyproject_section(config_path: Path, *, explicit: bool = False) -> dict[str, Any]:
    """Load `[tool.mock-drift]` from `config_path`; fail closed on invalid TOML or schema."""
    if not config_path.is_file():
        if explicit:
            raise ScanEnvironmentError(f"Configuration file not found: {config_path}")
        return {}
    try:
        raw_text = config_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ScanEnvironmentError(
            f"Unable to read configuration file {config_path}: {exc}"
        ) from exc
    try:
        parsed = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError as exc:
        raise ScanEnvironmentError(f"Malformed TOML in {config_path}: {exc}") from exc

    tool_section = parsed.get("tool")
    if tool_section is None:
        return {}
    if not isinstance(tool_section, dict):
        raise ScanEnvironmentError(f"Invalid [tool] section in {config_path}: expected a table.")
    section = tool_section.get("mock-drift")
    if section is None:
        return {}
    if not isinstance(section, dict):
        raise ScanEnvironmentError(
            f"Invalid [tool.mock-drift] section in {config_path}: expected a table."
        )

    unknown = sorted(set(section) - _ALLOWED_TOML_KEYS)
    if unknown:
        raise ScanEnvironmentError(
            f"Unknown key(s) in [tool.mock-drift] ({config_path}): {', '.join(unknown)}"
        )

    validated: dict[str, Any] = {}
    for key in ("targets", "test-paths", "src-roots", "exclude"):
        if key in section:
            validated[key] = _parse_str_list(section[key], key, config_path)
    if "suppression-marker" in section:
        marker = section["suppression-marker"]
        if not isinstance(marker, str) or not marker.strip():
            raise ScanEnvironmentError(
                f"Invalid [tool.mock-drift].suppression-marker in {config_path}: "
                "expected a non-empty string."
            )
        validated["suppression-marker"] = marker.strip()
    if "report-only" in section:
        report_only = section["report-only"]
        if not isinstance(report_only, bool):
            raise ScanEnvironmentError(
                f"Invalid [tool.mock-drift].report-only in {config_path}: expected a boolean."
            )
        validated["report-only"] = report_only
    return validated


def resolve_config(
    root: Path,
    *,
    config_path: Path | None = None,
    targets: Sequence[str] | None = None,
    test_paths: Sequence[str] | None = None,
    src_roots: Sequence[str] | None = None,
    exclude: Sequence[str] | None = None,
    suppression_marker: str | None = None,
    report_only: bool | None = None,
) -> MockDriftConfig:
    """Merge CLI overrides > `[tool.mock-drift]` > defaults and require non-empty `targets`."""
    explicit_config = config_path is not None
    cfg_file = (config_path if config_path is not None else root / "pyproject.toml").resolve()
    toml_cfg = load_pyproject_section(cfg_file, explicit=explicit_config)

    effective_targets = (
        _split_targets(targets)
        if targets is not None
        else _split_targets(toml_cfg.get("targets", ()))
    )
    if not effective_targets:
        raise ScanEnvironmentError(
            "No target production packages configured. "
            "Pass --target <package> or add the following section to pyproject.toml:\n\n"
            f"{_COPYABLE_CONFIG_SNIPPET}"
        )

    effective_test_paths = (
        tuple(p.strip() for p in test_paths if p.strip())
        if test_paths is not None
        else toml_cfg.get("test-paths", DEFAULT_TEST_PATHS)
    )
    if not effective_test_paths:
        raise ScanEnvironmentError("test-paths must contain at least one path.")

    effective_src_roots = (
        tuple(p.strip() for p in src_roots if p.strip())
        if src_roots is not None
        else toml_cfg.get("src-roots", DEFAULT_SRC_ROOTS)
    )
    if not effective_src_roots:
        raise ScanEnvironmentError("src-roots must contain at least one directory.")

    effective_exclude = (
        tuple(p.strip() for p in exclude if p.strip())
        if exclude is not None
        else toml_cfg.get("exclude", DEFAULT_EXCLUDE)
    )

    effective_marker = (
        suppression_marker.strip()
        if suppression_marker is not None
        else toml_cfg.get("suppression-marker", DEFAULT_SUPPRESSION_MARKER)
    )
    if not effective_marker:
        raise ScanEnvironmentError("suppression-marker must be a non-empty string.")

    effective_report_only = (
        report_only if report_only is not None else bool(toml_cfg.get("report-only", False))
    )

    return MockDriftConfig(
        targets=effective_targets,
        test_paths=effective_test_paths,
        src_roots=effective_src_roots,
        exclude=effective_exclude,
        suppression_marker=effective_marker,
        report_only=effective_report_only,
    )
