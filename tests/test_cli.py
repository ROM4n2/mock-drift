"""CLI integration tests for mock-drift."""

from __future__ import annotations

from pathlib import Path

import pytest

from mock_drift.cli import main


def _write(root: Path, rel: str, content: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")


def test_cli_reads_pyproject_and_detects_violation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        "pyproject.toml",
        '[tool.mock-drift]\ntargets = ["app"]\n',
    )
    _write(tmp_path, "src/app/worker.py", "def run() -> int:\n    return 1\n")
    _write(
        tmp_path,
        "tests/test_worker.py",
        (
            "from app import worker\n"
            "def test_stale(monkeypatch):\n"
            '    monkeypatch.setattr(worker, "old_helper", lambda: 0)\n'
        ),
    )

    code = main(["--root", str(tmp_path)])
    captured = capsys.readouterr()

    assert code == 1
    assert "tests/test_worker.py:3 | old_helper | app.worker" in captured.out
    assert "FAIL:" in captured.err


def test_cli_positional_paths_scan_only_requested_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        "src/app/mod.py",
        "def alive() -> int:\n    return helper()\ndef helper() -> int:\n    return 1\n",
    )
    _write(
        tmp_path,
        "tests/test_clean.py",
        (
            "from app import mod\n"
            "def test_clean(monkeypatch):\n"
            '    monkeypatch.setattr(mod, "helper", lambda: 2)\n'
        ),
    )
    _write(
        tmp_path,
        "tests/test_dirty.py",
        (
            "from app import mod\n"
            "def test_dirty(monkeypatch):\n"
            '    monkeypatch.setattr(mod, "removed", lambda: 2)\n'
        ),
    )

    assert main(["--root", str(tmp_path), "--target", "app", "tests/test_clean.py"]) == 0
    assert "Scanned 1 Python file(s)" in capsys.readouterr().out

    assert main(["--root", str(tmp_path), "--target", "app", "tests/test_dirty.py"]) == 1
    assert "tests/test_dirty.py:3 | removed | app.mod" in capsys.readouterr().out


def test_cli_missing_positional_path_returns_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["--root", str(tmp_path), "--target", "app", "tests/does_not_exist.py"])
    assert code == 2
    assert "Scan path does not exist" in capsys.readouterr().err


def test_cli_report_only_returns_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "src/app/mod.py", "x = 1\n")
    _write(
        tmp_path,
        "tests/test_mod.py",
        (
            "from app import mod\n"
            "def test_stale(monkeypatch):\n"
            '    monkeypatch.setattr(mod, "missing_sym", 1)\n'
        ),
    )

    code = main(["--root", str(tmp_path), "--target", "app", "--report-only"])
    captured = capsys.readouterr()
    assert code == 0
    assert "tests/test_mod.py:3 | missing_sym | app.mod" in captured.out
    assert "--report-only" in captured.out


def test_cli_version_uses_package_metadata(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import importlib.metadata

    monkeypatch.setattr(importlib.metadata, "version", lambda pkg: "9.9.9-test")

    with pytest.raises(SystemExit) as exc_info:
        main(["--version"])

    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == "mock-drift 9.9.9-test"


def test_cli_version_reports_installed_distribution_version(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import importlib.metadata

    expected = importlib.metadata.version("mock-drift")
    with pytest.raises(SystemExit) as exc_info:
        main(["--version"])

    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"mock-drift {expected}"
