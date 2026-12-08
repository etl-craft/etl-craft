"""Build the versioned documentation site that the Docs and Release workflows deploy.

Usage: ``python scripts/build_docs_site.py OUT_DIR [--repo PATH] [--pypi-url URL]``

The site has one directory per published version and a version selector:

- ``dev`` is built from the repository's working tree;
- each published release tag ``vX.Y.Z``, ``vX.Y.ZaN`` or ``vX.Y.ZrcN`` is built under its own
  version name, in a temporary worktree with that tag's own source and documentation
  dependencies, and the maintained API renderer; alphas are labelled ``<version> (alpha)``;
- when ``--pypi-url`` is passed, only tags whose version is published on PyPI (plus any
  ``--include-version``) are built;
- the newest published version also gets the alias ``latest``.

The site root redirects to ``latest``, or to ``dev`` before the first published release. mike
assembles the versions on the local branch ``docs-site-build``, which exists only while the
script runs; the finished site is written to OUT_DIR, which must not exist yet.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
BUILD_BRANCH = "docs-site-build"
RELEASE_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:(a|rc)(\d+))?$")
PRERELEASE_RANK = {"a": 0, "rc": 1}
# mike commits each version to the build branch; this identity signs those local commits.
COMMITTER = {
    "GIT_COMMITTER_NAME": "etl-craft documentation build",
    "GIT_COMMITTER_EMAIL": "docs-build@localhost",
}

RENDERERS = ("gen_python_api.py", "gen_ref_pages.py")
"""The Python API renderer, under its current name and the name older releases call it."""


def version_sort_key(version: str) -> tuple[int, int, int, int, int]:
    """Order ``X.Y.Z``, ``X.Y.ZaN`` and ``X.Y.ZrcN`` versions numerically (PEP 440)."""
    match = RELEASE_TAG.match(f"v{version}")
    if match is None:
        raise ValueError(f"not a release version: {version!r}")
    major, minor, patch, pre_kind, pre_num = match.groups()
    if pre_kind is None:
        return (int(major), int(minor), int(patch), 2, 0)
    return (int(major), int(minor), int(patch), PRERELEASE_RANK[pre_kind], int(pre_num))


def version_title(version: str) -> str | None:
    """Return the selector label for pre-release versions, or None for final/dev."""
    match = RELEASE_TAG.match(f"v{version}")
    if match is None:
        return None
    pre_kind = match.group(4)
    if pre_kind == "a":
        return f"{version} (alpha)"
    if pre_kind == "rc":
        return f"{version} (rc)"
    return None


def release_versions(
    tags: Iterable[str], *, published: Collection[str] | None = None
) -> list[tuple[str, str]]:
    """Return ``(version, tag)`` per published release tag, oldest first.

    Accepts ``vX.Y.Z``, ``vX.Y.ZaN`` and ``vX.Y.ZrcN``. When ``published`` is given, tags whose
    version is not in ``published`` are excluded.
    """
    matched: dict[str, str] = {}
    for tag in tags:
        if RELEASE_TAG.match(tag) is None:
            continue
        version = tag[1:]
        if published is not None and version not in published:
            continue
        matched[version] = tag
    ordered = sorted(matched, key=version_sort_key)
    return [(version, matched[version]) for version in ordered]


def fetch_published_versions(pypi_url: str, *, timeout: float = 30.0) -> set[str]:
    """Return the version strings published on PyPI at ``pypi_url`` (404 means none yet)."""
    request = Request(pypi_url, headers={"Accept": "application/json", "User-Agent": "etl-craft"})
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        if error.code == 404:
            return set()
        raise RuntimeError(f"{pypi_url}: HTTP {error.code}") from error
    except (URLError, OSError, ValueError) as error:
        raise RuntimeError(f"{pypi_url}: {error}") from error
    releases = payload.get("releases") if isinstance(payload, dict) else None
    if not isinstance(releases, dict):
        raise RuntimeError(f"{pypi_url}: unexpected JSON payload (missing 'releases')")
    return {
        str(version)
        for version, files in releases.items()
        if isinstance(files, list) and len(files) > 0
    }


def deploy_args(version: str, *, latest: bool) -> list[str]:
    """Build the ``mike deploy`` arguments that add ``version`` to the build branch."""
    args = ["deploy", "--branch", BUILD_BRANCH, "--alias-type", "copy"]
    if title := version_title(version):
        args.extend(["--title", title])
    if latest:
        return [*args, "--update-aliases", version, "latest"]
    return [*args, version]


def mike_executable() -> str | None:
    """Return the ``mike`` command installed next to the running interpreter, if any."""
    return shutil.which("mike", path=str(Path(sys.executable).parent))


def _run(command: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None) -> str:
    result = subprocess.run(
        list(command), cwd=cwd, env=env, check=True, capture_output=True, text=True
    )
    return result.stdout


def _branch_exists(repo: Path) -> bool:
    probe = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{BUILD_BRANCH}"],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    return probe.returncode == 0


def _deploy(
    repo: Path, command: Sequence[str], version: str, *, latest: bool, env: Mapping[str, str]
) -> None:
    """Let mike render once, with strict validation and the original YAML tags preserved."""
    try:
        config = yaml.compose((repo / "mkdocs.yml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise subprocess.CalledProcessError(1, command, stderr=str(error)) from error
    if not isinstance(config, yaml.MappingNode):
        raise subprocess.CalledProcessError(
            1, command, stderr=f"{repo / 'mkdocs.yml'}: expected a YAML mapping"
        )
    config.value = [(key, value) for key, value in config.value if key.value != "strict"]
    config.value.append(
        (
            yaml.ScalarNode("tag:yaml.org,2002:str", "strict"),
            yaml.ScalarNode("tag:yaml.org,2002:bool", "true"),
        )
    )
    with tempfile.NamedTemporaryFile(
        mode="w", dir=repo, suffix=".yml", encoding="utf-8", delete=False
    ) as file:
        file.write(yaml.serialize(config))
    try:
        _run(
            [*command, *deploy_args(version, latest=latest), "--config-file", file.name],
            cwd=repo,
            env=env,
        )
    finally:
        Path(file.name).unlink()


def _build_release(
    repo: Path, version: str, tag: str, *, latest: bool, env: Mapping[str, str]
) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch) / "tree"
        _run(["git", "worktree", "add", "--detach", str(tree), tag], cwd=repo)
        try:
            # The renderer uses the release's modules and guides, with shared navigation text.
            for name in RENDERERS:
                if (tree / "docs" / name).exists():
                    shutil.copy2(repo / "docs" / RENDERERS[0], tree / "docs" / name)
            uv_mike = ["uv", "run", "--locked", "--no-default-groups", "--group", "docs", "mike"]
            _deploy(tree, uv_mike, version, latest=latest, env=env)
        finally:
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(tree)],
                cwd=repo,
                capture_output=True,
                check=False,
            )


def _export(repo: Path, out: Path) -> None:
    out.mkdir(parents=True)
    archive = subprocess.Popen(
        ["git", "archive", "--format=tar", BUILD_BRANCH], cwd=repo, stdout=subprocess.PIPE
    )
    subprocess.run(["tar", "-x", "-C", str(out)], stdin=archive.stdout, check=True)
    if archive.stdout is not None:
        archive.stdout.close()
    if archive.wait() != 0:
        raise subprocess.CalledProcessError(archive.returncode, "git archive")


def build(
    repo: Path, out: Path, mike: str, *, published: Collection[str] | None = None
) -> list[str]:
    """Build every version into ``out`` and return the version names, newest release first."""
    versions = release_versions(
        _run(["git", "tag", "--list"], cwd=repo).split(), published=published
    )
    env = {**os.environ, **COMMITTER}
    env["PATH"] = os.pathsep.join((str(Path(sys.executable).parent), env.get("PATH", "")))
    # Each release is built in its own worktree environment, not the one running this script.
    env.pop("VIRTUAL_ENV", None)
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    try:
        for index, (version, tag) in enumerate(versions):
            _build_release(repo, version, tag, latest=index == len(versions) - 1, env=env)
        _deploy(repo, [mike], "dev", latest=False, env=env)
        default = "latest" if versions else "dev"
        _run([mike, "set-default", "--branch", BUILD_BRANCH, default], cwd=repo, env=env)
        _export(repo, out)
        for version in [
            *(version for version, _ in versions),
            "dev",
            *(["latest"] if versions else []),
        ]:
            _run(
                [
                    sys.executable,
                    str(repo / "scripts" / "check_docs_content.py"),
                    str(out / version),
                ],
                cwd=repo,
            )
    finally:
        subprocess.run(
            ["git", "branch", "-D", BUILD_BRANCH], cwd=repo, capture_output=True, check=False
        )
    return [version for version, _ in reversed(versions)] + ["dev"]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(description="Build the versioned documentation site.")
    parser.add_argument("out", type=Path, help="directory to write the site to (must not exist)")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT, help="the repository to build")
    parser.add_argument(
        "--pypi-url",
        help="PyPI JSON API URL; when set, build only tags whose version is published there",
    )
    parser.add_argument(
        "--include-version",
        action="append",
        default=[],
        help=(
            "treat this version as published alongside --pypi-url "
            "(avoids CDN lag right after upload)"
        ),
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Build the site; return 0, 1 when a build step fails, or 2 for a usage error."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    out: Path = args.out.resolve()
    repo: Path = args.repo.resolve()
    if out.exists():
        print(f"{out} already exists; remove it or choose another directory", file=sys.stderr)
        return 2
    if _branch_exists(repo):
        print(
            f"branch {BUILD_BRANCH} already exists in {repo}; delete it with "
            f"`git branch -D {BUILD_BRANCH}` and run again",
            file=sys.stderr,
        )
        return 2
    mike = mike_executable()
    if mike is None:
        print("mike is not installed; run `uv sync --group docs`", file=sys.stderr)
        return 2
    published: set[str] | None = None
    if args.pypi_url:
        try:
            published = fetch_published_versions(args.pypi_url) | set(args.include_version)
        except RuntimeError as error:
            print(f"failed to query published PyPI versions: {error}", file=sys.stderr)
            return 1
    try:
        versions = build(repo, out, mike, published=published)
    except subprocess.CalledProcessError as error:
        command = error.cmd if isinstance(error.cmd, str) else " ".join(error.cmd)
        print(f"documentation build failed: {command}", file=sys.stderr)
        if error.stderr:
            print(error.stderr, file=sys.stderr)
        return 1
    print(f"site with versions {', '.join(versions)} written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
