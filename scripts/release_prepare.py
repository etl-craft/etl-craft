"""Prepare CHANGELOG.md and pyproject.toml for a release version.

Usage: ``python scripts/release_prepare.py VERSION [--date YYYY-MM-DD] [--repo DIR]``

Moves the entries under ``## [Unreleased]`` in ``CHANGELOG.md`` into
``## [VERSION] - <date>``, leaves an empty ``## [Unreleased]`` section above it, updates the
bottom link references, sets ``[project].version`` in ``pyproject.toml`` to ``VERSION``, and
records the version's Engine DB fixture (``scripts/schema_fixture.py``; needs local PostgreSQL).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import schema_fixture
from release_gate import is_release_version
from suites import REPO_ROOT

REPO_URL = "https://github.com/etl-craft/etl-craft"
UNRELEASED_HEADER = "## [Unreleased]"
LINK_REF_RE = re.compile(r"^\[[^\]]+\]:\s+\S+\s*$")
PROJECT_SECTION_RE = re.compile(r"^\[project\]\s*$")
SECTION_RE = re.compile(r"^\[.+\]\s*$")
VERSION_LINE_RE = re.compile(r'^(version\s*=\s*)"[^"]*"(\s*(?:#.*)?)$')


def update_changelog(text: str, version: str, release_date: str) -> str:
    """Move ``[Unreleased]`` entries into ``## [<version>] - <release_date>``."""
    lines = text.splitlines()
    target_prefix = f"## [{version}]"
    if any(line == target_prefix or line.startswith(f"{target_prefix} ") for line in lines):
        raise ValueError(f"CHANGELOG.md already contains section {target_prefix!r}")

    try:
        unreleased_idx = lines.index(UNRELEASED_HEADER)
    except ValueError as error:
        raise ValueError(f"CHANGELOG.md is missing {UNRELEASED_HEADER!r}") from error

    body_end = len(lines)
    for idx in range(unreleased_idx + 1, len(lines)):
        if lines[idx].startswith("## [") or LINK_REF_RE.match(lines[idx]):
            body_end = idx
            break

    unreleased_body = "\n".join(lines[unreleased_idx + 1 : body_end]).strip()
    if not unreleased_body:
        raise ValueError(
            "CHANGELOG.md has no entries under '## [Unreleased]'; "
            "add release notes before running release-prepare"
        )

    tail_lines = lines[body_end:]
    # Split any existing bottom link references from older version sections.
    links_start = len(tail_lines)
    for idx, line in enumerate(tail_lines):
        if LINK_REF_RE.match(line):
            links_start = idx
            break
    older_sections = "\n".join(tail_lines[:links_start]).strip()
    existing_links = [
        line
        for line in tail_lines[links_start:]
        if line.strip() and not line.startswith("[Unreleased]:")
    ]

    prefix = "\n".join(lines[:unreleased_idx]).rstrip()
    parts = [
        prefix,
        "",
        UNRELEASED_HEADER,
        "",
        f"## [{version}] - {release_date}",
        "",
        unreleased_body,
    ]
    if older_sections:
        parts.extend(["", older_sections])
    links = [
        f"[Unreleased]: {REPO_URL}/compare/v{version}...HEAD",
        f"[{version}]: {REPO_URL}/releases/tag/v{version}",
        *existing_links,
    ]
    parts.extend(["", *links])
    return "\n".join(parts) + "\n"


def update_pyproject_version(text: str, version: str) -> str:
    """Set ``version = "<version>"`` inside the ``[project]`` table of ``pyproject.toml``."""
    lines = text.splitlines()
    in_project = False
    replaced = False
    updated: list[str] = []
    for line in lines:
        if PROJECT_SECTION_RE.match(line):
            in_project = True
        elif in_project and SECTION_RE.match(line):
            in_project = False
        if in_project and not replaced and (match := VERSION_LINE_RE.match(line)):
            updated.append(f'{match.group(1)}"{version}"{match.group(2)}')
            replaced = True
        else:
            updated.append(line)
    if not replaced:
        raise ValueError("pyproject.toml is missing 'version = \"...\"' under [project]")
    return "\n".join(updated) + "\n"


def prepare_release(version: str, repo: Path, release_date: str | None = None) -> None:
    """Update ``CHANGELOG.md`` and ``pyproject.toml`` in ``repo`` for ``version``."""
    if not is_release_version(version):
        raise ValueError(
            f"release version {version!r} is invalid; expected X.Y.Z, X.Y.ZaN or X.Y.ZrcN"
        )
    date_str = release_date or datetime.now(UTC).date().isoformat()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
        raise ValueError(f"release date {date_str!r} is invalid; expected YYYY-MM-DD")

    changelog_path = repo / "CHANGELOG.md"
    pyproject_path = repo / "pyproject.toml"
    new_changelog = update_changelog(changelog_path.read_text(encoding="utf-8"), version, date_str)
    new_pyproject = update_pyproject_version(pyproject_path.read_text(encoding="utf-8"), version)
    changelog_path.write_text(new_changelog, encoding="utf-8")
    pyproject_path.write_text(new_pyproject, encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; return 0 on success, 2 on usage or validation error."""
    parser = argparse.ArgumentParser(
        description=(
            "Move [Unreleased] CHANGELOG entries into VERSION and set pyproject.toml version."
        )
    )
    parser.add_argument("version", help="release version (X.Y.Z, X.Y.ZaN, or X.Y.ZrcN)")
    parser.add_argument("--date", help="release date in YYYY-MM-DD (default: today UTC)")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT, help="repository root")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    try:
        prepare_release(args.version, args.repo.resolve(), args.date)
        schema_fixture.write(args.version, args.repo.resolve())
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(f"prepared CHANGELOG.md, pyproject.toml and the Engine DB fixture for {args.version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
