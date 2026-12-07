"""Configuration parsing, CLI precedence, and missing-targets error tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from mock_drift import ScanEnvironmentError, discover_root, resolve_config
from mock_drift.cli import main


def test_missing_targets_returns_two_with_copyable_toml_snippet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ok.py").write_text("x = 1\n", encoding="utf-8")

    code = main(["--root", str(tmp_path)])
    captured = capsys.readouterr()

    assert code == 2
    assert "[tool.mock-drift]" in captured.err
    assert 'targets = ["your_package"]' in captured.err


def test_pyproject_section_loads_all_supported_keys(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[tool.mock-drift]\n'
        'targets = ["pkg_a", "pkg_b"]\n'
        'test-paths = ["unit_tests"]\n'
        'src-roots = ["src"]\n'
        'exclude = ["**/fixtures/**"]\n'
        'suppression-marker = "no-drift:"\n'
        "report-only = true\n",
        encoding="utf-8",
    )

    cfg = resolve_config(tmp_path)
    assert cfg.targets == ("pkg_a", "pkg_b")
    assert cfg.test_paths == ("unit_tests",)
    assert cfg.src_roots == ("src",)
    assert cfg.exclude == ("**/fixtures/**",)
    assert cfg.suppression_marker == "no-drift:"
    assert cfg.report_only is True


def test_cli_overrides_pyproject_values(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.mock-drift]\ntargets = ["from_toml"]\nsrc-roots = ["old_src"]\n',
        encoding="utf-8",
    )

    cfg = resolve_config(
        tmp_path,
        targets=["cli_a,cli_b"],
        src_roots=["src"],
        test_paths=["spec"],
    )
    assert cfg.targets == ("cli_a", "cli_b")
    assert cfg.src_roots == ("src",)
    assert cfg.test_paths == ("spec",)


def test_invalid_toml_or_schema_raises_environment_error(tmp_path: Path) -> None:
    bad_toml = tmp_path / "pyproject.toml"
    bad_toml.write_text("[tool.mock-drift\ntargets = ['x']\n", encoding="utf-8")
    with pytest.raises(ScanEnvironmentError, match="Malformed TOML"):
        resolve_config(tmp_path)

    unknown_key = tmp_path / "pyproject.toml"
    unknown_key.write_text('[tool.mock-drift]\ntarget = ["x"]\n', encoding="utf-8")
    with pytest.raises(ScanEnvironmentError, match="Unknown key"):
        resolve_config(tmp_path)

    wrong_type = tmp_path / "pyproject.toml"
    wrong_type.write_text('[tool.mock-drift]\ntargets = "x"\n', encoding="utf-8")
    with pytest.raises(ScanEnvironmentError, match="expected a list"):
        resolve_config(tmp_path)


def test_explicit_missing_config_raises_environment_error(tmp_path: Path) -> None:
    with pytest.raises(ScanEnvironmentError, match="Configuration file not found"):
        resolve_config(tmp_path, config_path=tmp_path / "missing.toml")


def test_discover_root_walks_up_to_pyproject(tmp_path: Path) -> None:
    nested = tmp_path / "a" / "b" / "c"
    nested.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")

    assert discover_root(nested) == tmp_path.resolve()
