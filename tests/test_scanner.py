"""Core AST scanner, suppression, and exit-code tests for mock-drift."""

from __future__ import annotations

import io
from pathlib import Path

from mock_drift import MockDriftConfig, collect_sites, comments_by_line, run_scan, suppression_state


def _make_tree(
    tmp_path: Path,
    files: dict[str, str],
    *,
    dirs: tuple[str, ...] = ("tests",),
) -> Path:
    root = tmp_path / "repo"
    for sub in dirs:
        (root / sub).mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    return root


def _default_cfg(*targets: str) -> MockDriftConfig:
    return MockDriftConfig(targets=targets or ("app",))


_MODULE_USES_GET = (
    "import httpx\n"
    "\n"
    "\n"
    "def fetch_shelf(url: str) -> object:\n"
    "    return httpx.get(url)\n"
)

_MODULE_USES_STREAM = (
    "import httpx\n"
    "\n"
    "\n"
    "def fetch_shelf(url: str) -> object:\n"
    '    with httpx.stream("GET", url) as resp:\n'
    "        return resp\n"
)

_TEST_PATCHES_ATTRIBUTE = (
    "from app.routes import encounter as encounter_mod\n"
    "\n"
    "\n"
    "def test_pull(monkeypatch):\n"
    "    fake = object()\n"
    '    monkeypatch.setattr(encounter_mod.httpx, "stream", fake)\n'
)

_INCIDENT_TREE = {
    "tests/test_sample.py": _TEST_PATCHES_ATTRIBUTE,
    "app/routes/encounter.py": _MODULE_USES_GET,
}


def _scan_tuples(root: Path, cfg: MockDriftConfig | None = None) -> list[tuple[int, str, str, str]]:
    res = collect_sites(root, config=cfg or _default_cfg())
    return [(site.line, site.symbol, site.module, site.obj) for site in res.sites]


def test_flags_patch_to_symbol_without_call_site(tmp_path: Path) -> None:
    root = _make_tree(tmp_path, _INCIDENT_TREE)
    assert _scan_tuples(root) == [
        (6, "stream", "app.routes.encounter", "encounter_mod.httpx")
    ]


def test_passes_when_symbol_is_still_called_as_attribute(tmp_path: Path) -> None:
    root = _make_tree(
        tmp_path,
        {
            "tests/test_sample.py": _TEST_PATCHES_ATTRIBUTE,
            "app/routes/encounter.py": _MODULE_USES_STREAM,
        },
    )
    out, err = io.StringIO(), io.StringIO()
    assert run_scan(root, config=_default_cfg(), out=out, err=err) == 0
    assert "0 drift candidate(s)" in out.getvalue()
    assert "PASS:" in out.getvalue()


_DEAD_NAME_MODULE = "def _helper() -> int:\n    return 1\n"

_CALLED_NAME_MODULE = (
    "def _helper() -> int:\n"
    "    return 1\n"
    "\n"
    "\n"
    "def use() -> int:\n"
    "    return _helper()\n"
)

_TEST_PATCHES_NAME = (
    "from app import helper_mod\n"
    "\n"
    "\n"
    "def test_x(monkeypatch):\n"
    '    monkeypatch.setattr(helper_mod, "_helper", lambda: 2)\n'
)


def test_flags_dead_name_patch(tmp_path: Path) -> None:
    root = _make_tree(
        tmp_path,
        {"tests/test_sample.py": _TEST_PATCHES_NAME, "app/helper_mod.py": _DEAD_NAME_MODULE},
    )
    assert _scan_tuples(root) == [(5, "_helper", "app.helper_mod", "helper_mod")]


def test_passes_when_name_is_called_in_module(tmp_path: Path) -> None:
    root = _make_tree(
        tmp_path,
        {"tests/test_sample.py": _TEST_PATCHES_NAME, "app/helper_mod.py": _CALLED_NAME_MODULE},
    )
    assert _scan_tuples(root) == []


def test_passes_when_symbol_is_own_export_via_all(tmp_path: Path) -> None:
    module_source = (
        '__all__ = ["stream"]\n'
        "\n"
        "\n"
        "def stream(x: object) -> object:\n"
        "    return x\n"
    )
    root = _make_tree(
        tmp_path,
        {"tests/test_sample.py": _TEST_PATCHES_ATTRIBUTE, "app/routes/encounter.py": module_source},
    )
    out, err = io.StringIO(), io.StringIO()
    assert run_scan(root, config=_default_cfg(), out=out, err=err) == 0
    assert "0 drift candidate(s)" in out.getvalue()


def test_flags_bare_reexport_without_all(tmp_path: Path) -> None:
    module_source = "from elsewhere.api import stream\n"
    root = _make_tree(
        tmp_path,
        {"tests/test_sample.py": _TEST_PATCHES_ATTRIBUTE, "app/routes/encounter.py": module_source},
    )
    assert _scan_tuples(root) == [
        (6, "stream", "app.routes.encounter", "encounter_mod.httpx")
    ]


def test_flags_bare_reexport_even_when_listed_in_all(tmp_path: Path) -> None:
    module_source = (
        '__all__ = ["stream"]\n'
        "from elsewhere.api import stream\n"
    )
    root = _make_tree(
        tmp_path,
        {"tests/test_sample.py": _TEST_PATCHES_ATTRIBUTE, "app/routes/encounter.py": module_source},
    )
    assert _scan_tuples(root) == [
        (6, "stream", "app.routes.encounter", "encounter_mod.httpx")
    ]


def test_passes_when_package_init_exports_submodule_via_all(tmp_path: Path) -> None:
    init_source = 'from app.pkg import helper\n\n__all__ = ["helper"]\n'
    test_source = (
        "import app.pkg as pkg\n"
        "\n"
        "def test_x(monkeypatch):\n"
        '    monkeypatch.setattr(pkg, "helper", object())\n'
    )
    root = _make_tree(
        tmp_path,
        {
            "tests/test_sample.py": test_source,
            "app/pkg/__init__.py": init_source,
            "app/pkg/helper.py": "x = 1\n",
        },
    )
    assert _scan_tuples(root) == []


def test_multiline_patch_reports_call_line(tmp_path: Path) -> None:
    source = (
        "from app.routes import encounter as encounter_mod\n"
        "\n"
        "def test_pull(monkeypatch):\n"
        "    fake = object()\n"
        "    monkeypatch.setattr(\n"
        "        encounter_mod.httpx,\n"
        '        "stream",\n'
        "        fake,\n"
        "    )\n"
    )
    root = _make_tree(
        tmp_path,
        {"tests/test_sample.py": source, "app/routes/encounter.py": _MODULE_USES_GET},
    )
    assert _scan_tuples(root) == [
        (5, "stream", "app.routes.encounter", "encounter_mod.httpx")
    ]


def test_ignores_non_target_and_stdlib_module(tmp_path: Path) -> None:
    source = (
        "import os.path\n"
        "\n"
        "def test_x(monkeypatch):\n"
        '    monkeypatch.setattr(os.path, "exists", lambda p: True)\n'
    )
    root = _make_tree(tmp_path, {"tests/test_sample.py": source})
    assert _scan_tuples(root) == []


def test_ignores_unresolvable_local_variable(tmp_path: Path) -> None:
    source = (
        "def test_x(monkeypatch):\n"
        "    target = object()\n"
        '    monkeypatch.setattr(target, "anything", lambda: None)\n'
    )
    root = _make_tree(tmp_path, {"tests/test_sample.py": source})
    assert _scan_tuples(root) == []


def test_ignores_non_string_symbol(tmp_path: Path) -> None:
    source = (
        "from app.routes import encounter as encounter_mod\n"
        "\n"
        "def test_x(monkeypatch):\n"
        '    name = "stream"\n'
        "    monkeypatch.setattr(encounter_mod.httpx, name, lambda *a, **k: None)\n"
    )
    root = _make_tree(
        tmp_path, {"tests/test_sample.py": source, "app/routes/encounter.py": _MODULE_USES_GET}
    )
    assert _scan_tuples(root) == []


def test_ignores_string_addressed_setattr(tmp_path: Path) -> None:
    source = (
        "def test_x(monkeypatch):\n"
        '    monkeypatch.setattr("app.routes.encounter.httpx.stream", lambda *a, **k: None)\n'
    )
    root = _make_tree(
        tmp_path, {"tests/test_sample.py": source, "app/routes/encounter.py": _MODULE_USES_GET}
    )
    assert _scan_tuples(root) == []


def test_ignores_other_setattr_receivers(tmp_path: Path) -> None:
    source = (
        "from app.routes import encounter as encounter_mod\n"
        "\n"
        "def test_x(patcher):\n"
        '    patcher.setattr(encounter_mod.httpx, "stream", lambda *a, **k: None)\n'
    )
    root = _make_tree(
        tmp_path, {"tests/test_sample.py": source, "app/routes/encounter.py": _MODULE_USES_GET}
    )
    assert _scan_tuples(root) == []


def _sample_with_marker(marker_line: str, *, above: bool) -> str:
    lines = [
        "from app.routes import encounter as encounter_mod",
        "",
        "def test_pull(monkeypatch):",
    ]
    if above:
        lines.append(f"    # {marker_line}")
        lines.append('    monkeypatch.setattr(encounter_mod.httpx, "stream", object())')
    else:
        lines.append(
            f'    monkeypatch.setattr(encounter_mod.httpx, "stream", object())  # {marker_line}'
        )
    return "\n".join(lines) + "\n"


def test_suppression_same_line_exempts_and_prints_reason(tmp_path: Path) -> None:
    source = _sample_with_marker("mock-drift-ok: imported dynamically at call time", above=False)
    root = _make_tree(
        tmp_path, {"tests/test_sample.py": source, "app/routes/encounter.py": _MODULE_USES_GET}
    )
    out, err = io.StringIO(), io.StringIO()
    assert run_scan(root, config=_default_cfg(), out=out, err=err) == 0
    assert "[exempt] mock-drift-ok: imported dynamically at call time" in out.getvalue()


def test_suppression_line_above_exempts(tmp_path: Path) -> None:
    source = _sample_with_marker("mock-drift-ok: comment placed on line above", above=True)
    root = _make_tree(
        tmp_path, {"tests/test_sample.py": source, "app/routes/encounter.py": _MODULE_USES_GET}
    )
    out, err = io.StringIO(), io.StringIO()
    assert run_scan(root, config=_default_cfg(), out=out, err=err) == 0
    assert "[exempt] mock-drift-ok: comment placed on line above" in out.getvalue()


def test_suppression_empty_reason_is_rejected(tmp_path: Path) -> None:
    source = _sample_with_marker("mock-drift-ok:", above=False)
    root = _make_tree(
        tmp_path, {"tests/test_sample.py": source, "app/routes/encounter.py": _MODULE_USES_GET}
    )
    out, err = io.StringIO(), io.StringIO()
    assert run_scan(root, config=_default_cfg(), out=out, err=err) == 1
    assert "empty reason after mock-drift-ok:" in out.getvalue()


def test_suppression_marker_in_string_literal_is_ignored() -> None:
    source = (
        "def test_pull() -> None:\n"
        '    note = "mock-drift-ok: fake exemption"\n'
        "    fake = object()\n"
    )
    comments = comments_by_line(source)
    exempt, _reason, empty_reason = suppression_state(comments, 3)
    assert exempt is False
    assert empty_reason is False


def test_run_scan_violation_returns_one(tmp_path: Path) -> None:
    root = _make_tree(tmp_path, _INCIDENT_TREE)
    out, err = io.StringIO(), io.StringIO()
    assert run_scan(root, config=_default_cfg(), out=out, err=err) == 1
    assert "tests/test_sample.py:6 | stream | app.routes.encounter" in out.getvalue()
    assert "FAIL:" in err.getvalue()


def test_run_scan_report_only_returns_zero(tmp_path: Path) -> None:
    root = _make_tree(
        tmp_path,
        dict(_INCIDENT_TREE, **{"tests/other.py": _TEST_PATCHES_ATTRIBUTE}),
    )
    out, err = io.StringIO(), io.StringIO()
    assert run_scan(root, config=_default_cfg(), report_only=True, out=out, err=err) == 0
    assert "2 drift candidate(s)" in out.getvalue()
    assert "--report-only" in out.getvalue()


def test_run_scan_environment_errors_return_two(tmp_path: Path) -> None:
    cfg = _default_cfg()
    out, err = io.StringIO(), io.StringIO()
    assert run_scan(tmp_path / "absent", config=cfg, out=out, err=err) == 2
    assert "ERROR:" in err.getvalue()

    missing_tests = _make_tree(tmp_path / "m1", {"app/mod.py": "x = 1\n"}, dirs=("app",))
    err = io.StringIO()
    assert run_scan(missing_tests, config=cfg, out=out, err=err) == 2
    assert "does not exist" in err.getvalue()

    empty_tests = _make_tree(tmp_path / "m2", {})
    err = io.StringIO()
    assert run_scan(empty_tests, config=cfg, out=out, err=err) == 2
    assert "No Python files found" in err.getvalue()

    bad_test = _make_tree(tmp_path / "m3", {"tests/test_bad.py": "def broken(:\n"})
    err = io.StringIO()
    assert run_scan(bad_test, config=cfg, out=out, err=err) == 2
    assert "Unable to parse test file" in err.getvalue()

    bad_target = _make_tree(
        tmp_path / "m4",
        {
            "tests/test_sample.py": _TEST_PATCHES_ATTRIBUTE,
            "app/routes/encounter.py": "def broken(:\n",
        },
    )
    err = io.StringIO()
    assert run_scan(bad_target, config=cfg, out=out, err=err) == 2
    assert "Unable to parse target module" in err.getvalue()
