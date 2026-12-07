"""Command-line interface for mock-drift."""

from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import io
import sys
from collections.abc import Sequence
from pathlib import Path

from mock_drift import __version__
from mock_drift.config import ScanEnvironmentError, discover_root, resolve_config
from mock_drift.scanner import run_scan


def _package_version() -> str:
    try:
        return importlib.metadata.version("mock-drift")
    except importlib.metadata.PackageNotFoundError:
        return __version__


def _reconfigure_utf8(stream: object) -> None:
    if isinstance(stream, io.TextIOWrapper):
        with contextlib.suppress(ValueError):
            stream.reconfigure(encoding="utf-8", errors="replace")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mock-drift",
        description=(
            "Detect stale monkeypatch.setattr, unittest.mock.patch / patch.object, "
            "and mocker.patch targets whose patched symbol is no longer referenced "
            "in the target production module."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="Optional test files or directories to scan instead of configured test-paths.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help=(
            "Project root directory (defaults to nearest ancestor containing "
            "pyproject.toml, or current working directory)."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to pyproject.toml (defaults to <root>/pyproject.toml).",
    )
    parser.add_argument(
        "-t",
        "--target",
        action="append",
        dest="targets",
        default=None,
        metavar="PKG",
        help=(
            "Target top-level production package name (repeatable or comma-separated; "
            "overrides [tool.mock-drift].targets)."
        ),
    )
    parser.add_argument(
        "--tests-dir",
        action="append",
        dest="test_paths",
        default=None,
        metavar="PATH",
        help="Test directory or file to scan relative to root (repeatable; overrides test-paths).",
    )
    parser.add_argument(
        "--src-root",
        action="append",
        dest="src_roots",
        default=None,
        metavar="DIR",
        help=(
            "Source root directory used to resolve target modules "
            "(repeatable; overrides src-roots)."
        ),
    )
    parser.add_argument(
        "--exclude",
        action="append",
        dest="exclude",
        default=None,
        metavar="GLOB",
        help="Glob pattern or directory name to exclude (repeatable; overrides exclude).",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        default=None,
        help="Report drift candidates without failing (exits 0; env/config errors still exit 2).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {_package_version()}",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning exit code 0, 1, or 2."""
    _reconfigure_utf8(sys.stdout)
    _reconfigure_utf8(sys.stderr)

    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    root: Path = discover_root() if args.root is None else args.root.resolve()
    try:
        config = resolve_config(
            root,
            config_path=args.config,
            targets=args.targets,
            test_paths=args.test_paths,
            src_roots=args.src_roots,
            exclude=args.exclude,
            report_only=args.report_only,
        )
    except ScanEnvironmentError as exc:
        print(f"[mock-drift] ERROR: {exc}", file=sys.stderr)
        return 2

    return run_scan(root, config=config, paths=args.paths)


if __name__ == "__main__":
    raise SystemExit(main())
