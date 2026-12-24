"""Enforce an explicit allow-list on every warning and non-reraising broad except in src/etl_craft.

Usage:
  python scripts/check_warnings_and_excepts.py

Every ``logger.warning``, ``warnings.warn`` and broad ``except`` (``Exception``, ``BaseException``
or bare ``except:``) that does not re-raise must be listed in
``scripts/warnings-excepts-allowlist.toml`` with a one-line reason explaining why it is not a
warn-and-continue shortcut or a default-on-unread fallback. Any new or removed site fails the check
until the allow-list is updated.
"""

from __future__ import annotations

import ast
import sys
import tomllib
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE = REPO_ROOT / "src/etl_craft"
ALLOWLIST = REPO_ROOT / "scripts/warnings-excepts-allowlist.toml"


def _functions(tree: ast.AST) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    found: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                name = f"{prefix}{child.name}"
                found.append((name, child))
                visit(child, f"{name}.")
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    return found


def _enclosing(tree: ast.AST) -> dict[int, str]:
    names: dict[int, str] = {}
    for name, node in _functions(tree):
        for line in range(node.lineno, (node.end_lineno or node.lineno) + 1):
            names[line] = name
    return names


def _raises(handler: ast.ExceptHandler) -> bool:
    pending: list[ast.AST] = list(handler.body)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Raise):
            return True
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            pending.extend(ast.iter_child_nodes(node))
    return False


def _is_broad(node: ast.expr | None) -> bool:
    if node is None:
        return True
    if isinstance(node, ast.Tuple):
        return any(_is_broad(element) for element in node.elts)
    return isinstance(node, ast.Name) and node.id in {"Exception", "BaseException"}


def _is_warning_call(node: ast.Call) -> bool:
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr in {"warning", "warn"}
        and isinstance(func.value, ast.Name)
        and func.value.id in {"logger", "warnings", "log"}
    )


def scan(package_root: Path = PACKAGE, *, rel_root: Path | None = None) -> dict[str, Counter[str]]:
    """Return counts of ``broad_except`` and ``warning`` sites keyed by ``relpath::enclosing``."""
    base = rel_root or REPO_ROOT
    broad: Counter[str] = Counter()
    warnings: Counter[str] = Counter()
    for path in sorted(package_root.rglob("*.py")):
        rel = path.relative_to(base).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        enclosing = _enclosing(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and _is_broad(node.type) and not _raises(node):
                broad[f"{rel}::{enclosing.get(node.lineno, '<module>')}"] += 1
            elif isinstance(node, ast.Call) and _is_warning_call(node):
                warnings[f"{rel}::{enclosing.get(node.lineno, '<module>')}"] += 1
    return {"broad_except": broad, "warning": warnings}


def load_allowlist(path: Path = ALLOWLIST) -> dict[str, dict[str, tuple[int, str]]]:
    """Read ``scripts/warnings-excepts-allowlist.toml`` and validate each entry has a reason."""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    parsed: dict[str, dict[str, tuple[int, str]]] = {"broad_except": {}, "warning": {}}
    for section in ("broad_except", "warning"):
        entries = raw.get(section, {})
        if not isinstance(entries, dict):
            raise ValueError(f"{path}: [{section}] must be a table")
        for key, value in entries.items():
            if isinstance(value, str):
                count, reason = 1, value.strip()
            elif isinstance(value, dict):
                count = int(value.get("count", 1))
                reason = str(value.get("reason", "")).strip()
            else:
                raise ValueError(f"{path}: [{section}].{key!r} must be a string or table")
            if not reason:
                raise ValueError(f"{path}: [{section}].{key!r} must include a non-empty reason")
            if count < 1:
                raise ValueError(f"{path}: [{section}].{key!r} count must be >= 1")
            parsed[section][str(key)] = (count, reason)
    return parsed


def check(
    package_root: Path = PACKAGE,
    allowlist_path: Path = ALLOWLIST,
    *,
    rel_root: Path | None = None,
) -> list[str]:
    """Compare scanned sites against the allow-list; return every discrepancy."""
    found = scan(package_root, rel_root=rel_root)
    allowed = load_allowlist(allowlist_path)
    problems: list[str] = []
    for section in ("broad_except", "warning"):
        actual = found[section]
        expected = allowed[section]
        for key in sorted(set(actual) | set(expected)):
            got = actual.get(key, 0)
            want = expected[key][0] if key in expected else 0
            if got > want:
                problems.append(
                    f"[{section}] unlisted or extra site: {key} (found {got}, allowed {want}); "
                    "fix warn-and-continue / swallowed-except or document why in "
                    f"{allowlist_path.name}"
                )
            elif got < want:
                problems.append(
                    f"[{section}] stale allow-list entry: {key} (found {got}, allowed {want}); "
                    f"update {allowlist_path.name}"
                )
    return problems


def main() -> int:
    problems = check()
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1
    found = scan()
    print(
        f"warnings-excepts: ok "
        f"({sum(found['broad_except'].values())} broad-except, "
        f"{sum(found['warning'].values())} warning sites allow-listed)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
