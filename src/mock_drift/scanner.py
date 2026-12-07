"""AST scanner and mock-drift evaluator."""

from __future__ import annotations

import ast
import io
import re
import sys
import tokenize
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple, TextIO

from mock_drift.config import (
    DEFAULT_SUPPRESSION_MARKER,
    MockDriftConfig,
    ScanEnvironmentError,
    resolve_config,
)

MAX_SNIPPET_CHARS = 120


class RawHit(NamedTuple):
    """Single AST hit before reference checking and suppression matching."""

    line: int
    symbol: str
    module: str
    obj: str


class _ParsedHit(NamedTuple):
    """Internal AST hit carrying depth-based definition-allowance semantics."""

    line: int
    symbol: str
    module: str
    obj: str
    allow_defined: bool = False


class Site(NamedTuple):
    """Confirmed mock-drift candidate with suppression metadata."""

    path: str
    line: int
    symbol: str
    module: str
    obj: str
    exempt: bool
    reason: str
    empty_reason: bool
    marker: str = DEFAULT_SUPPRESSION_MARKER

    def render(self) -> str:
        """Format one diagnostic line for stdout."""
        head = f"{self.path}:{self.line} | {self.symbol} | {self.module} | obj={self.obj!r}"
        if self.exempt:
            return f"{head} | [exempt] {self.marker} {self.reason}"
        if self.empty_reason:
            return (
                f"{head} | [violation] empty reason after {self.marker}; exemption ignored"
            )
        return head


class ScanResult(NamedTuple):
    """Summary returned by `collect_sites`."""

    files_scanned: int
    patch_sites: int
    sites: list[Site]


def _collapse_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _clip(text: str, limit: int = MAX_SNIPPET_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "..."


def _compile_suppression_re(marker: str) -> re.Pattern[str]:
    return re.compile(re.escape(marker) + r"(?P<reason>.*)")


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Convert a POSIX-style glob (with `**`) into an anchored regex."""
    norm = pattern.replace("\\", "/").strip("/")
    i = 0
    parts: list[str] = ["^"]
    n = len(norm)
    while i < n:
        if norm[i : i + 2] == "**":
            if i + 2 < n and norm[i + 2] == "/":
                parts.append("(?:.+/)?")
                i += 3
            else:
                parts.append(".*")
                i += 2
        elif norm[i] == "*":
            parts.append("[^/]*")
            i += 1
        elif norm[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(norm[i]))
            i += 1
    parts.append("$")
    return re.compile("".join(parts))


def _compile_excludes(patterns: Sequence[str]) -> list[tuple[str | None, re.Pattern[str] | None]]:
    compiled: list[tuple[str | None, re.Pattern[str] | None]] = []
    for pat in patterns:
        norm = pat.replace("\\", "/").strip()
        if not norm:
            continue
        if "/" not in norm and not any(ch in norm for ch in "*?["):
            compiled.append((norm, None))
        else:
            compiled.append((None, _glob_to_regex(norm)))
    return compiled


def _is_excluded(
    rel_posix: str,
    parts: tuple[str, ...],
    compiled_excludes: Sequence[tuple[str | None, re.Pattern[str] | None]],
) -> bool:
    for segment, regex in compiled_excludes:
        if segment is not None and segment in parts:
            return True
        if regex is not None and regex.match(rel_posix):
            return True
    return False


def _resolve_src_roots(root: Path, src_roots: Sequence[str]) -> tuple[Path, ...]:
    resolved: list[Path] = []
    for item in src_roots:
        raw = Path(item)
        candidate = (raw if raw.is_absolute() else root / raw).resolve()
        if candidate not in resolved:
            resolved.append(candidate)
    return tuple(resolved)


def _module_aliases(tree: ast.Module) -> dict[str, str]:
    """Extract static top-level/nested `import` and `from ... import` bindings."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.asname:
                    aliases[item.asname] = item.name
                else:
                    top = item.name.split(".")[0]
                    aliases.setdefault(top, top)
        elif isinstance(node, ast.ImportFrom):
            if node.module is None or node.level:
                continue
            for item in node.names:
                if item.name == "*":
                    continue
                aliases[item.asname or item.name] = f"{node.module}.{item.name}"
    return aliases


def _module_file(src_roots: Sequence[Path], dotted: str) -> Path | None:
    """Resolve `a.b.c` across `src_roots` as `a/b/c.py` or `a/b/c/__init__.py`."""
    if not dotted:
        return None
    parts = dotted.split(".")
    for src_root in src_roots:
        base = src_root.joinpath(*parts)
        candidate = base.with_suffix(".py")
        if candidate.is_file():
            return candidate
        package_init = base / "__init__.py"
        if package_init.is_file():
            return package_init
    return None


def _resolve_expr_dotted(aliases: dict[str, str], expr: ast.expr) -> str | None:
    """Resolve an `ast.Name` / `ast.Attribute` chain through static import `aliases`."""
    attrs: list[str] = []
    node: ast.expr = expr
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    base = aliases.get(node.id)
    if base is None:
        return None
    return base if not attrs else base + "." + ".".join(reversed(attrs))


def _resolve_module(
    src_roots: Sequence[Path], aliases: dict[str, str], expr: ast.expr
) -> tuple[str, Path] | None:
    """Resolve `<obj>` to the longest reachable `(dotted_module, file_path)` prefix."""
    candidate = _resolve_expr_dotted(aliases, expr)
    if candidate is None:
        return None
    parts = candidate.split(".")
    for end in range(len(parts), 0, -1):
        dotted = ".".join(parts[:end])
        path = _module_file(src_roots, dotted)
        if path is not None:
            return dotted, path
    return None


def _resolve_dotted_target(
    src_roots: Sequence[Path],
    target_roots: frozenset[str],
    dotted_target: str,
) -> tuple[str, str, bool] | None:
    """Resolve a dotted patch target string into `(module, symbol, allow_defined)`.

    - Matches the longest reachable production module prefix leaving >= 1 trailing segment.
    - Depth == 1 (`<prod_mod>.<sym>`): returns `(prod_mod, sym, False)`.
    - Depth >= 2 (`<prod_mod>.<ClassOrObj>.<attr>...`): returns `(prod_mod, ClassOrObj, True)`.
    """
    if not dotted_target:
        return None
    parts = dotted_target.split(".")
    if len(parts) < 2 or not all(part.isidentifier() for part in parts):
        return None
    if parts[0] not in target_roots:
        return None
    for end in range(len(parts) - 1, 0, -1):
        module = ".".join(parts[:end])
        if _module_file(src_roots, module) is not None:
            remaining = parts[end:]
            return module, remaining[0], len(remaining) >= 2
    return None


def _is_target_module(dotted: str, target_roots: frozenset[str]) -> bool:
    return dotted.split(".")[0] in target_roots


class _SymbolReferenceVisitor(ast.NodeVisitor):
    """Name-based reference detector (excludes definition sites & plain imports)."""

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.found = False

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == self.symbol and not isinstance(node.ctx, ast.Store):
            self.found = True
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Name) and node.target.id == self.symbol:
            self.found = True
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == self.symbol:
            self.found = True
        self.generic_visit(node)


def _export_declared_names(tree: ast.Module) -> frozenset[str]:
    names: set[str] = set()
    for stmt in tree.body:
        if not isinstance(stmt, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "__all__" for t in stmt.targets):
            continue
        if isinstance(stmt.value, (ast.List, ast.Tuple, ast.Set)):
            for elt in stmt.value.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    names.add(elt.value)
    return frozenset(names)


def _own_member_names(tree: ast.Module) -> frozenset[str]:
    names: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(stmt.name)
        elif isinstance(stmt, ast.Assign):
            names.update(t.id for t in stmt.targets if isinstance(t, ast.Name))
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            names.add(stmt.target.id)
    return frozenset(names)


def _exports_own_member(
    src_roots: Sequence[Path], module: str, tree: ast.Module, symbol: str
) -> bool:
    """Allow unreferenced symbols that are self-owned `__all__` exports (not bare re-exports)."""
    if symbol not in _export_declared_names(tree):
        return False
    if symbol in _own_member_names(tree):
        return True
    module_path = _module_file(src_roots, module)
    if module_path is None or module_path.name != "__init__.py":
        return False
    return _module_file(src_roots, f"{module}.{symbol}") is not None


def _collect_target_names(target: ast.expr, names: set[str]) -> None:
    if isinstance(target, ast.Name):
        names.add(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            _collect_target_names(elt, names)
    elif isinstance(target, ast.Starred):
        _collect_target_names(target.value, names)


def _collect_scope_definitions(stmts: Sequence[ast.stmt], names: set[str]) -> None:
    """Collect module-scope definitions without descending into functions or classes."""
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(stmt.name)
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                _collect_target_names(target, names)
        elif isinstance(stmt, ast.AnnAssign):
            _collect_target_names(stmt.target, names)
        elif isinstance(stmt, ast.If):
            _collect_scope_definitions(stmt.body, names)
            _collect_scope_definitions(stmt.orelse, names)
        elif isinstance(stmt, (ast.Try, ast.TryStar)):
            _collect_scope_definitions(stmt.body, names)
            for handler in stmt.handlers:
                _collect_scope_definitions(handler.body, names)
            _collect_scope_definitions(stmt.orelse, names)
            _collect_scope_definitions(stmt.finalbody, names)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            _collect_scope_definitions(stmt.body, names)


def _module_references_symbol(
    src_roots: Sequence[Path],
    module: str,
    symbol: str,
    source: str,
    *,
    allow_defined: bool = False,
) -> bool:
    tree = ast.parse(source)
    visitor = _SymbolReferenceVisitor(symbol)
    visitor.visit(tree)
    if visitor.found:
        return True
    if allow_defined:
        defined: set[str] = set()
        _collect_scope_definitions(tree.body, defined)
        if symbol in defined:
            return True
    return _exports_own_member(src_roots, module, tree, symbol)


def _module_source(
    src_roots: Sequence[Path], module: str, sources: dict[str, str]
) -> str:
    if module not in sources:
        path = _module_file(src_roots, module)
        if path is None:
            raise ScanEnvironmentError(
                f"Target module file missing after resolution: {module}"
            )
        try:
            sources[module] = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise ScanEnvironmentError(
                f"Unable to read target module {path}: {exc}"
            ) from exc
    return sources[module]


def _module_reference_cached(
    src_roots: Sequence[Path],
    module: str,
    symbol: str,
    sources: dict[str, str],
    results: dict[tuple[str, str, bool], bool],
    *,
    allow_defined: bool = False,
) -> bool:
    key = (module, symbol, allow_defined)
    if key not in results:
        source = _module_source(src_roots, module, sources)
        try:
            results[key] = _module_references_symbol(
                src_roots, module, symbol, source, allow_defined=allow_defined
            )
        except SyntaxError as exc:
            raise ScanEnvironmentError(
                f"Unable to parse target module {module}:{exc.lineno}: {exc.msg}"
            ) from exc
    return results[key]


def _kw_map(call: ast.Call) -> dict[str, ast.expr]:
    """Return explicit keyword arguments (ignoring `**kwargs` unpacking)."""
    return {kw.arg: kw.value for kw in call.keywords if kw.arg is not None}


def _get_arg(
    call: ast.Call,
    kw_args: dict[str, ast.expr],
    pos: int,
    name: str,
) -> ast.expr | None:
    if name in kw_args:
        return kw_args[name]
    if pos < len(call.args):
        if any(isinstance(arg, ast.Starred) for arg in call.args[: pos + 1]):
            return None
        return call.args[pos]
    return None


def _is_bool_literal(expr: ast.expr | None, expected: bool) -> bool:
    return isinstance(expr, ast.Constant) and expr.value is expected


def _classify_patch_call(func: ast.expr, aliases: dict[str, str]) -> str | None:
    """Classify supported mock/monkeypatch call expressions."""
    if (
        isinstance(func, ast.Attribute)
        and func.attr == "setattr"
        and isinstance(func.value, ast.Name)
        and func.value.id == "monkeypatch"
    ):
        return "monkeypatch_setattr"

    if "mocker" not in aliases:
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "patch"
            and isinstance(func.value, ast.Name)
            and func.value.id == "mocker"
        ):
            return "patch_dotted"
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "object"
            and isinstance(func.value, ast.Attribute)
            and func.value.attr == "patch"
            and isinstance(func.value.value, ast.Name)
            and func.value.value.id == "mocker"
        ):
            return "patch_object"

    dotted_func = _resolve_expr_dotted(aliases, func)
    if dotted_func == "unittest.mock.patch":
        return "patch_dotted"
    if dotted_func == "unittest.mock.patch.object":
        return "patch_object"
    return None


def _extract_object_hit(
    sub: ast.Call,
    target_expr: ast.expr,
    symbol_expr: ast.expr | None,
    src_roots: Sequence[Path],
    aliases: dict[str, str],
    target_roots: frozenset[str],
) -> _ParsedHit | None:
    if not (isinstance(symbol_expr, ast.Constant) and isinstance(symbol_expr.value, str)):
        return None
    resolved = _resolve_module(src_roots, aliases, target_expr)
    if resolved is None:
        return None
    dotted, _path = resolved
    if not _is_target_module(dotted, target_roots):
        return None
    return _ParsedHit(
        line=sub.lineno,
        symbol=symbol_expr.value,
        module=dotted,
        obj=_clip(_collapse_whitespace(ast.unparse(target_expr))),
        allow_defined=False,
    )


def _extract_dotted_hit(
    sub: ast.Call,
    target_expr: ast.expr | None,
    src_roots: Sequence[Path],
    target_roots: frozenset[str],
) -> _ParsedHit | None:
    if not (isinstance(target_expr, ast.Constant) and isinstance(target_expr.value, str)):
        return None
    resolved = _resolve_dotted_target(src_roots, target_roots, target_expr.value)
    if resolved is None:
        return None
    module, symbol, allow_defined = resolved
    return _ParsedHit(
        line=sub.lineno,
        symbol=symbol,
        module=module,
        obj=_clip(target_expr.value),
        allow_defined=allow_defined,
    )


def _extract_call_hit(
    sub: ast.Call,
    src_roots: Sequence[Path],
    aliases: dict[str, str],
    target_roots: frozenset[str],
) -> _ParsedHit | None:
    kind = _classify_patch_call(sub.func, aliases)
    if kind is None:
        return None
    kw_args = _kw_map(sub)

    if kind == "monkeypatch_setattr":
        target_expr = _get_arg(sub, kw_args, 0, "target")
        if target_expr is None:
            return None
        if isinstance(target_expr, ast.Constant) and isinstance(target_expr.value, str):
            if _is_bool_literal(kw_args.get("raising"), False):
                return None
            if len(sub.args) < 2 and "name" not in kw_args and "value" not in kw_args:
                return None
            return _extract_dotted_hit(sub, target_expr, src_roots, target_roots)
        if _is_bool_literal(_get_arg(sub, kw_args, 3, "raising"), False):
            return None
        symbol_expr = _get_arg(sub, kw_args, 1, "name")
        return _extract_object_hit(sub, target_expr, symbol_expr, src_roots, aliases, target_roots)

    if kind == "patch_dotted":
        if _is_bool_literal(_get_arg(sub, kw_args, 3, "create"), True):
            return None
        target_expr = _get_arg(sub, kw_args, 0, "target")
        return _extract_dotted_hit(sub, target_expr, src_roots, target_roots)

    if kind == "patch_object":
        if _is_bool_literal(_get_arg(sub, kw_args, 4, "create"), True):
            return None
        target_expr = _get_arg(sub, kw_args, 0, "target")
        if target_expr is None:
            return None
        attr_expr = _get_arg(sub, kw_args, 1, "attribute")
        return _extract_object_hit(sub, target_expr, attr_expr, src_roots, aliases, target_roots)

    return None


def _visit_mock_calls(
    node: ast.AST,
    src_roots: Sequence[Path],
    aliases: dict[str, str],
    target_roots: frozenset[str],
) -> list[_ParsedHit]:
    hits: list[_ParsedHit] = []
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        hit = _extract_call_hit(sub, src_roots, aliases, target_roots)
        if hit is not None:
            hits.append(hit)
    return hits


def scan_test_source(
    source: str,
    root: Path,
    *,
    targets: Sequence[str],
    src_roots: Sequence[str] = (".", "src"),
) -> list[RawHit]:
    """Scan a single test source string for supported mock/monkeypatch call hits."""
    tree = ast.parse(source)
    aliases = _module_aliases(tree)
    resolved_src_roots = _resolve_src_roots(root, src_roots)
    target_roots = frozenset(targets)
    unique: list[RawHit] = []
    seen: set[tuple[int, str, str, str]] = set()
    for hit in _visit_mock_calls(tree, resolved_src_roots, aliases, target_roots):
        key = (hit.line, hit.symbol, hit.module, hit.obj)
        if key in seen:
            continue
        seen.add(key)
        unique.append(RawHit(line=hit.line, symbol=hit.symbol, module=hit.module, obj=hit.obj))
    unique.sort(key=lambda hit: (hit.line, hit.symbol, hit.module))
    return unique


def comments_by_line(source: str) -> dict[int, list[str]]:
    """Collect comment tokens indexed by 1-based line number."""
    comments: dict[int, list[str]] = {}
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                comments.setdefault(token.start[0], []).append(token.string)
    except (tokenize.TokenError, IndentationError, SyntaxError, ValueError):
        return {}
    return comments


def suppression_state(
    comments: dict[int, list[str]],
    line: int,
    *,
    marker: str = DEFAULT_SUPPRESSION_MARKER,
) -> tuple[bool, str, bool]:
    """Return `(exempt, reason, empty_reason)` inspecting `line` and `line - 1`."""
    pattern = _compile_suppression_re(marker)
    exempt = False
    reason = ""
    empty_reason = False
    for probe in (line, line - 1):
        if probe < 1:
            continue
        for comment in comments.get(probe, []):
            for match in pattern.finditer(comment):
                tail = match.group("reason").strip()
                if tail:
                    if not exempt:
                        exempt = True
                        reason = tail
                else:
                    empty_reason = True
    return exempt, reason, empty_reason


def _relative_posix(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _collect_test_files(
    root: Path,
    config: MockDriftConfig,
    paths: Sequence[Path],
) -> list[Path]:
    compiled_excludes = _compile_excludes(config.exclude)
    collected: list[Path] = []
    seen: set[Path] = set()

    def _add_file(file_path: Path) -> None:
        resolved = file_path.resolve()
        if resolved in seen:
            return
        rel = _relative_posix(resolved, root)
        if _is_excluded(rel, Path(rel).parts, compiled_excludes):
            return
        seen.add(resolved)
        collected.append(resolved)

    def _walk_dir(dir_path: Path) -> None:
        for child in sorted(dir_path.rglob("*.py")):
            if child.is_file():
                _add_file(child)

    if paths:
        for raw_path in paths:
            candidate = (raw_path if raw_path.is_absolute() else root / raw_path).resolve()
            if not candidate.exists():
                raise ScanEnvironmentError(f"Scan path does not exist: {candidate}")
            if candidate.is_dir():
                _walk_dir(candidate)
            elif candidate.is_file():
                if candidate.suffix != ".py":
                    raise ScanEnvironmentError(
                        f"Expected a Python file (.py), got: {candidate}"
                    )
                _add_file(candidate)
            else:
                raise ScanEnvironmentError(f"Unsupported scan path: {candidate}")
        if not collected:
            raise ScanEnvironmentError("No Python files found in the specified scan paths.")
        return sorted(collected, key=lambda p: _relative_posix(p, root))

    for raw_tp in config.test_paths:
        tp = Path(raw_tp)
        candidate = (tp if tp.is_absolute() else root / tp).resolve()
        if not candidate.exists():
            raise ScanEnvironmentError(f"Configured test path does not exist: {candidate}")
        if candidate.is_dir():
            _walk_dir(candidate)
        elif candidate.is_file():
            if candidate.suffix != ".py":
                raise ScanEnvironmentError(
                    f"Configured test path is not a Python file: {candidate}"
                )
            _add_file(candidate)
        else:
            raise ScanEnvironmentError(f"Unsupported configured test path: {candidate}")

    if not collected:
        joined = ", ".join(config.test_paths)
        raise ScanEnvironmentError(
            f"No Python files found under configured test-paths ({joined})."
        )
    return sorted(collected, key=lambda p: _relative_posix(p, root))


def collect_sites(
    root: Path,
    *,
    config: MockDriftConfig | None = None,
    paths: Sequence[Path] = (),
) -> ScanResult:
    """Scan test files under `root` and return `(files_scanned, patch_sites, drift_sites)`."""
    resolved_root = root.resolve()
    if not resolved_root.is_dir():
        raise ScanEnvironmentError(
            f"Root directory does not exist or is not a directory: {resolved_root}"
        )

    eff_config = resolve_config(resolved_root) if config is None else config
    if not eff_config.targets:
        raise ScanEnvironmentError("At least one target package must be configured.")

    test_files = _collect_test_files(resolved_root, eff_config, paths)
    resolved_src_roots = _resolve_src_roots(resolved_root, eff_config.src_roots)
    target_roots = frozenset(eff_config.targets)
    module_sources: dict[str, str] = {}
    reference_cache: dict[tuple[str, str, bool], bool] = {}
    patch_sites = 0
    sites: list[Site] = []

    for test_path in test_files:
        try:
            source = test_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise ScanEnvironmentError(f"Unable to read test file {test_path}: {exc}") from exc
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            raise ScanEnvironmentError(
                f"Unable to parse test file {test_path}:{exc.lineno}: {exc.msg}"
            ) from exc

        aliases = _module_aliases(tree)
        unique: list[_ParsedHit] = []
        seen: set[tuple[int, str, str, str, bool]] = set()
        for hit in _visit_mock_calls(tree, resolved_src_roots, aliases, target_roots):
            key = (hit.line, hit.symbol, hit.module, hit.obj, hit.allow_defined)
            if key not in seen:
                seen.add(key)
                unique.append(hit)
        unique.sort(key=lambda h: (h.line, h.symbol, h.module))

        patch_sites += len(unique)
        if not unique:
            continue

        comments = comments_by_line(source)
        rel_path = _relative_posix(test_path, resolved_root)
        for hit in unique:
            if _module_reference_cached(
                resolved_src_roots,
                hit.module,
                hit.symbol,
                module_sources,
                reference_cache,
                allow_defined=hit.allow_defined,
            ):
                continue
            exempt, reason, empty_reason = suppression_state(
                comments, hit.line, marker=eff_config.suppression_marker
            )
            sites.append(
                Site(
                    path=rel_path,
                    line=hit.line,
                    symbol=hit.symbol,
                    module=hit.module,
                    obj=hit.obj,
                    exempt=exempt,
                    reason=reason,
                    empty_reason=empty_reason,
                    marker=eff_config.suppression_marker,
                )
            )

    sites.sort(key=lambda site: (site.path, site.line, site.symbol))
    return ScanResult(files_scanned=len(test_files), patch_sites=patch_sites, sites=sites)


def run_scan(
    root: Path,
    *,
    config: MockDriftConfig | None = None,
    paths: Sequence[Path] = (),
    report_only: bool | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Execute scan and write diagnostics; return exit code 0, 1, or 2."""
    stdout: TextIO = sys.stdout if out is None else out
    stderr: TextIO = sys.stderr if err is None else err

    try:
        eff_config = resolve_config(root.resolve()) if config is None else config
        eff_report_only = eff_config.report_only if report_only is None else report_only
        result = collect_sites(root, config=eff_config, paths=paths)
    except ScanEnvironmentError as exc:
        print(f"[mock-drift] ERROR: {exc}", file=stderr)
        return 2

    violations = [site for site in result.sites if not site.exempt]
    for site in result.sites:
        print(site.render(), file=stdout)

    exempt_count = len(result.sites) - len(violations)
    print(
        f"[mock-drift] Scanned {result.files_scanned} Python file(s); "
        f"{result.patch_sites} production patch site(s); "
        f"{len(result.sites)} drift candidate(s) "
        f"({exempt_count} exempt, {len(violations)} violation(s)).",
        file=stdout,
    )

    if eff_report_only:
        print(
            "[mock-drift] --report-only: reporting only; exit code forced to 0 "
            "(environment errors still exit 2).",
            file=stdout,
        )
        return 0
    if violations:
        print(
            f"[mock-drift] FAIL: {len(violations)} unexempted mock-drift violation(s) "
            "(patched symbol is neither referenced nor a self-owned __all__ export "
            "in target module).",
            file=stderr,
        )
        return 1
    print("[mock-drift] PASS: no unexempted mock-drift violations.", file=stdout)
    return 0
