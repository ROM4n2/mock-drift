"""Tests for src/ layouts, multiple source roots, multiple targets, and exclude globs."""

from __future__ import annotations

from pathlib import Path

from mock_drift import MockDriftConfig, collect_sites


def _write(root: Path, rel: str, content: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")


def test_resolves_target_in_src_layout(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/myservice/client.py",
        "import httpx\n\ndef fetch(url: str) -> object:\n    return httpx.get(url)\n",
    )
    _write(
        tmp_path,
        "tests/test_client.py",
        (
            "from myservice import client\n"
            "\n"
            "def test_fetch(monkeypatch):\n"
            '    monkeypatch.setattr(client.httpx, "stream", object())\n'
        ),
    )

    cfg = MockDriftConfig(targets=("myservice",))
    result = collect_sites(tmp_path, config=cfg)

    assert [(s.line, s.symbol, s.module) for s in result.sites] == [
        (4, "stream", "myservice.client")
    ]


def test_resolves_across_multiple_src_roots_and_targets(tmp_path: Path) -> None:
    _write(tmp_path, "packages/core/corepkg/api.py", "def dead() -> int:\n    return 1\n")
    _write(
        tmp_path,
        "packages/ext/extpkg/__init__.py",
        'from extpkg import sub\n__all__ = ["sub"]\n',
    )
    _write(tmp_path, "packages/ext/extpkg/sub.py", "VAL = 1\n")
    _write(
        tmp_path,
        "tests/test_multi.py",
        (
            "import corepkg.api as api\n"
            "import extpkg\n"
            "\n"
            "def test_both(monkeypatch):\n"
            '    monkeypatch.setattr(api, "dead", lambda: 2)\n'
            '    monkeypatch.setattr(extpkg, "sub", object())\n'
        ),
    )

    cfg = MockDriftConfig(
        targets=("corepkg", "extpkg"),
        src_roots=("packages/core", "packages/ext"),
    )
    result = collect_sites(tmp_path, config=cfg)

    assert result.patch_sites == 2
    assert [(s.line, s.symbol, s.module) for s in result.sites] == [
        (5, "dead", "corepkg.api")
    ]


def test_exclude_globs_skip_matching_test_files(tmp_path: Path) -> None:
    _write(tmp_path, "src/app/mod.py", "def dead() -> None:\n    pass\n")
    _write(
        tmp_path,
        "tests/fixtures/test_fixture_noise.py",
        (
            "from app import mod\n"
            "def test_noise(monkeypatch):\n"
            '    monkeypatch.setattr(mod, "dead", lambda: None)\n'
        ),
    )
    _write(
        tmp_path,
        "tests/test_real.py",
        "def test_ok() -> None:\n    assert True\n",
    )

    cfg = MockDriftConfig(targets=("app",), exclude=("**/fixtures/**", "**/__pycache__/**"))
    result = collect_sites(tmp_path, config=cfg)

    assert result.files_scanned == 1
    assert result.sites == []
