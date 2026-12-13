"""Tests for scripts/release_prepare.py (make release-prepare VERSION=...)."""

from __future__ import annotations

import pytest

from fixtures.scripts import load

pytestmark = pytest.mark.unit

release_prepare = load("release_prepare")


@pytest.fixture(autouse=True)
def fixtures_written(monkeypatch):
    """Record the Engine DB fixture writes; the real writer needs PostgreSQL (engine suite)."""
    written = []
    monkeypatch.setattr(
        release_prepare.schema_fixture, "write", lambda version, repo: written.append(version)
    )
    return written


def _write_repo(tmp_path, changelog: str, pyproject: str):
    (tmp_path / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    return tmp_path


def test_prepare_moves_unreleased_entries_and_updates_pyproject_version(
    tmp_path, capsys, fixtures_written
):
    changelog = (
        "# Changelog\n\n"
        "## [Unreleased]\n\n"
        "- First alpha feature.\n"
        "- Second alpha feature.\n\n"
        "[Unreleased]: https://github.com/etl-craft/etl-craft/commits/main\n"
    )
    pyproject = (
        '[project]\nname = "etl-craft"\nversion = "0.9.0a1"\n\n[tool.other]\nversion = "9.9.9"\n'
    )
    repo = _write_repo(tmp_path, changelog, pyproject)

    status = release_prepare.main(["0.9.0a2", "--date", "2026-12-12", "--repo", str(repo)])
    assert status == 0
    assert fixtures_written == ["0.9.0a2"]
    printed = capsys.readouterr().out
    assert "prepared CHANGELOG.md, pyproject.toml and the Engine DB fixture for 0.9.0a2" in printed

    updated_changelog = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert updated_changelog == (
        "# Changelog\n\n"
        "## [Unreleased]\n\n"
        "## [0.9.0a2] - 2026-12-12\n\n"
        "- First alpha feature.\n"
        "- Second alpha feature.\n\n"
        "[Unreleased]: https://github.com/etl-craft/etl-craft/compare/v0.9.0a2...HEAD\n"
        "[0.9.0a2]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a2\n"
    )
    updated_pyproject = (repo / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "0.9.0a2"\n' in updated_pyproject
    assert '[tool.other]\nversion = "9.9.9"\n' in updated_pyproject


def test_prepare_preserves_previous_release_sections_and_links(tmp_path):
    changelog = (
        "# Changelog\n\n"
        "## [Unreleased]\n\n"
        "- Follow-up fix.\n\n"
        "## [0.9.0a1] - 2026-12-08\n\n"
        "- Initial alpha.\n\n"
        "[Unreleased]: https://github.com/etl-craft/etl-craft/compare/v0.9.0a1...HEAD\n"
        "[0.9.0a1]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a1\n"
    )
    repo = _write_repo(tmp_path, changelog, '[project]\nversion = "0.9.0a1"\n')

    assert release_prepare.main(["0.9.0a2", "--date", "2026-12-15", "--repo", str(repo)]) == 0
    updated = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert updated == (
        "# Changelog\n\n"
        "## [Unreleased]\n\n"
        "## [0.9.0a2] - 2026-12-15\n\n"
        "- Follow-up fix.\n\n"
        "## [0.9.0a1] - 2026-12-08\n\n"
        "- Initial alpha.\n\n"
        "[Unreleased]: https://github.com/etl-craft/etl-craft/compare/v0.9.0a2...HEAD\n"
        "[0.9.0a2]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a2\n"
        "[0.9.0a1]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a1\n"
    )


@pytest.mark.parametrize(
    ("version", "changelog", "expected_error"),
    [
        ("0.9.0-beta", "# Changelog\n\n## [Unreleased]\n\n- Change.\n", "is invalid"),
        ("0.9.0a1", "# Changelog\n\n## [Unreleased]\n\n", "has no entries"),
        (
            "0.9.0a1",
            "# Changelog\n\n## [Unreleased]\n\n- New.\n\n## [0.9.0a1] - 2026-12-08\n\n- Old.\n",
            "already contains section",
        ),
        ("0.9.0a1", "# Changelog\n\n- Missing heading.\n", "missing '## [Unreleased]'"),
    ],
)
def test_prepare_refuses_invalid_inputs_without_modifying_files(
    tmp_path, capsys, version, changelog, expected_error
):
    pyproject = '[project]\nversion = "0.9.0a1"\n'
    repo = _write_repo(tmp_path, changelog, pyproject)
    assert release_prepare.main([version, "--date", "2026-12-08", "--repo", str(repo)]) == 2
    assert expected_error in capsys.readouterr().err
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == changelog
    assert (repo / "pyproject.toml").read_text(encoding="utf-8") == pyproject
