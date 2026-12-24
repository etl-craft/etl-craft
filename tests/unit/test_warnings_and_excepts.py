"""Verify every warning and non-reraising broad except in src/etl_craft is allow-listed."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_checker():
    path = REPO_ROOT / "scripts" / "check_warnings_and_excepts.py"
    spec = importlib.util.spec_from_file_location("check_warnings_and_excepts", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_repo_warnings_and_broad_excepts_match_allowlist():
    assert _load_checker().check() == []


def test_unlisted_warning_or_broad_except_fails_check(tmp_path: Path):
    pkg = tmp_path / "src" / "etl_craft"
    pkg.mkdir(parents=True)
    (pkg / "sample.py").write_text(
        "import logging\n"
        "logger = logging.getLogger(__name__)\n"
        "def bad_guess(value):\n"
        "    if not value:\n"
        "        logger.warning('bad value; guessing default')\n"
        "        return 'default'\n"
        "    try:\n"
        "        return int(value)\n"
        "    except Exception:\n"
        "        return 0\n",
        encoding="utf-8",
    )
    allowlist = tmp_path / "allowlist.toml"
    allowlist.write_text("[broad_except]\n[warning]\n", encoding="utf-8")
    problems = _load_checker().check(pkg, allowlist, rel_root=tmp_path)
    assert any(
        "[warning] unlisted or extra site: src/etl_craft/sample.py::bad_guess" in p
        for p in problems
    )
    assert any(
        "[broad_except] unlisted or extra site: src/etl_craft/sample.py::bad_guess" in p
        for p in problems
    )
