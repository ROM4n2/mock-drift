"""mock-drift: AST gate catching stale Python mock and monkeypatch targets."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from mock_drift.config import (
    DEFAULT_EXCLUDE,
    DEFAULT_SRC_ROOTS,
    DEFAULT_SUPPRESSION_MARKER,
    DEFAULT_TEST_PATHS,
    MockDriftConfig,
    ScanEnvironmentError,
    discover_root,
    resolve_config,
)
from mock_drift.scanner import (
    RawHit,
    ScanResult,
    Site,
    collect_sites,
    comments_by_line,
    run_scan,
    scan_test_source,
    suppression_state,
)

try:
    __version__ = version("mock-drift")
except PackageNotFoundError:
    __version__ = "0.2.0"

__all__ = [
    "DEFAULT_EXCLUDE",
    "DEFAULT_SRC_ROOTS",
    "DEFAULT_SUPPRESSION_MARKER",
    "DEFAULT_TEST_PATHS",
    "MockDriftConfig",
    "RawHit",
    "ScanEnvironmentError",
    "ScanResult",
    "Site",
    "__version__",
    "collect_sites",
    "comments_by_line",
    "discover_root",
    "resolve_config",
    "run_scan",
    "scan_test_source",
    "suppression_state",
]
