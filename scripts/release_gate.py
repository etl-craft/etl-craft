"""Decide whether HEAD can be released: every required suite needs passing evidence.

Usage: ``python scripts/release_gate.py [--version V] [--wheel PATH] [--repo DIR]``

Each suite in release/required-suites.toml must have an evidence file under
``release/evidence/<version>/`` that:

- names the suite and the version being released;
- was recorded from a clean working tree, on a commit that is an ancestor of HEAD;
- used the required marker and ran exactly the tests collected on HEAD;
- ran at least one test, and every test passed (no failures, errors, skips or xfails);
- has, since its commit, only evidence, changelog or release-note changes on top;
- for suites that test the wheel, records the same wheel as every other such suite, and the
  wheel given with ``--wheel`` when there is one.

Exits 0 when HEAD is releasable and 1 when it is not.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import schema_fixture
from suites import REPO_ROOT, Suite, evidence_dir, load_suites, project_version

SCHEMA = 2
MAX_GITHUB_RELEASE_NOTES = 120_000
NOT_PASSING = ("failed", "error", "skipped", "xfailed", "xpassed")
ALLOWED_AFTER_EVIDENCE = ("release/evidence/", "CHANGELOG.md", "docs/release-notes/")
RELEASE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:(?:a|rc)\d+)?$")
ALPHA_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+a\d+$")
PRERELEASE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:a|rc)\d+$")
RELEASE_BRANCH_PREFIX = "release/"
REFS_HEADS_PREFIX = "refs/heads/"


def is_release_version(version: str) -> bool:
    """Report whether ``version`` is an allowed X.Y.Z, X.Y.ZaN or X.Y.ZrcN release version."""
    return RELEASE_VERSION_RE.fullmatch(version) is not None


def is_alpha(version: str) -> bool:
    """Report whether ``version`` is an alpha pre-release (``X.Y.ZaN``)."""
    return ALPHA_VERSION_RE.fullmatch(version) is not None


def is_prerelease(version: str) -> bool:
    """Report whether ``version`` is a pre-release (``X.Y.ZaN`` or ``X.Y.ZrcN``)."""
    return PRERELEASE_VERSION_RE.fullmatch(version) is not None


def check_release_branch(
    ref: str, repo: Path, main_ref: str = "origin/main"
) -> tuple[str | None, list[str]]:
    """Verify ``ref`` is ``release/<version>`` matching pyproject.toml on a commit from main."""
    branch = ref.removeprefix(REFS_HEADS_PREFIX)
    if not branch.startswith(RELEASE_BRANCH_PREFIX):
        return None, [f"branch {branch!r} must start with {RELEASE_BRANCH_PREFIX!r}"]
    branch_version = branch.removeprefix(RELEASE_BRANCH_PREFIX)
    problems: list[str] = []
    if not is_release_version(branch_version):
        problems.append(
            f"release version {branch_version!r} is invalid; expected X.Y.Z, X.Y.ZaN or X.Y.ZrcN"
        )
    package_version = project_version(repo)
    if not is_release_version(package_version):
        problems.append(
            f"pyproject.toml version {package_version!r} is invalid; "
            "expected X.Y.Z, X.Y.ZaN or X.Y.ZrcN"
        )
    if branch_version != package_version:
        problems.append(
            f"release branch {branch!r} expects version {branch_version!r}, "
            f"but pyproject.toml declares {package_version!r}"
        )
    elif is_release_version(package_version):
        problems.extend(schema_fixture.check(package_version, repo))
    head = git(repo, "rev-parse", "HEAD")
    if head.returncode != 0 or not head.stdout.strip():
        problems.append("cannot resolve HEAD commit")
    else:
        sha = head.stdout.strip()
        ancestor = git(repo, "merge-base", "--is-ancestor", sha, main_ref)
        if ancestor.returncode != 0:
            problems.append(
                f"commit {sha[:12]} is not an ancestor of {main_ref}; "
                "cut the release branch from a commit already merged to main"
            )
    if problems:
        return None, problems
    return package_version, []


def extract_changelog_section(changelog: Path, version: str) -> str:
    """Return GitHub release notes for the version, linking to oversized sections."""
    lines = changelog.read_text(encoding="utf-8").splitlines()
    header = f"## [{version}]"
    start: int | None = None
    for index, line in enumerate(lines):
        if line == header or line.startswith(f"{header} "):
            start = index + 1
            break
    if start is None:
        raise ValueError(f"{changelog}: missing section {header!r}")
    body: list[str] = []
    for line in lines[start:]:
        if line.startswith("## [") or re.fullmatch(r"\[[^\]]+\]:\s+\S+", line):
            break
        body.append(line)
    text = "\n".join(body).strip()
    if not text:
        raise ValueError(f"{changelog}: section {header!r} is empty")
    if len(text) + 1 <= MAX_GITHUB_RELEASE_NOTES:
        return text + "\n"
    stage = " alpha" if is_alpha(version) else ""
    changelog_url = (
        f"https://github.com/etl-craft/etl-craft/blob/v{version}/CHANGELOG.md?plain=1#L{start}"
    )
    return (
        f"# etl-craft {version}{stage}\n\n"
        f"- [Full changelog]({changelog_url})\n"
        f"- [PyPI](https://pypi.org/project/etl-craft/{version}/)\n"
    )


@dataclass
class SuiteResult:
    """The gate's verdict on one suite."""

    suite: str
    problems: list[str] = field(default_factory=list)
    wheel_sha256: str | None = None

    @property
    def ok(self) -> bool:
        """Report whether the suite's evidence passed every check."""
        return not self.problems

    def refuse(self, file: Path, field: str, found: object, expected: str, remedy: str) -> None:
        """Record an evidence refusal with the offending field and its remedy."""
        self.problems.append(f"{file}: {field} found {found!r}; expected {expected}; {remedy}")


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run a git command in ``repo`` and return the completed process."""
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )


def sha256_of(path: Path) -> str:
    """Return the hex sha256 of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def changes_since(repo: Path, commit: str) -> list[str] | None:
    """Return the paths changed between ``commit`` and HEAD, or None when git cannot tell."""
    result = git(repo, "diff", "--name-only", commit, "HEAD")
    if result.returncode != 0:
        return None
    return [line for line in result.stdout.splitlines() if line]


def check_evidence(suite: Suite, evidence: dict[str, Any], version: str, repo: Path) -> list[str]:
    """Return every reason ``evidence`` does not show ``suite`` passing at ``version``."""
    problems = []
    if evidence.get("schema") != SCHEMA:
        problems.append(f"unsupported evidence schema {evidence.get('schema')!r}")
    if evidence.get("suite") != suite.name:
        problems.append(f"evidence is for suite {evidence.get('suite')!r}")
    if evidence.get("package_version") != version:
        problems.append(f"recorded at version {evidence.get('package_version')!r}, not {version}")
    if evidence.get("dirty") is not False:
        problems.append("recorded from a working tree with uncommitted changes")

    problems.extend(check_results(suite, evidence))
    if evidence.get("exit_status") != 0:
        problems.append(f"pytest exited with status {evidence.get('exit_status')!r}")
    if suite.wheel and not evidence.get("wheel_sha256"):
        problems.append("no wheel recorded; run the suite with --wheel")

    commit = evidence.get("commit")
    if not commit:
        problems.append("no commit recorded")
    elif git(repo, "merge-base", "--is-ancestor", str(commit), "HEAD").returncode != 0:
        problems.append(f"commit {str(commit)[:12]} is not an ancestor of HEAD")
    else:
        changed = changes_since(repo, str(commit))
        if changed is None:
            problems.append(f"cannot compare commit {str(commit)[:12]} with HEAD")
        else:
            other = [path for path in changed if not path.startswith(ALLOWED_AFTER_EVIDENCE)]
            if other:
                problems.append(f"changed since the evidence was recorded: {', '.join(other)}")
    return problems


def node_ids(value: Any) -> set[str] | None:
    """Read a nonempty, duplicate-free list of test ids without coercing malformed values."""
    if (
        not isinstance(value, list)
        or not value
        or any(not isinstance(node, str) or not node for node in value)
    ):
        return None
    nodes = set(value)
    return nodes if len(nodes) == len(value) else None


def check_results(suite: Suite, evidence: dict[str, Any]) -> list[str]:
    """Require one passing outcome per collected node and consistent summary counts."""
    problems = []
    if evidence.get("marker") != suite.marker:
        problems.append(f"recorded marker {evidence.get('marker')!r}, expected {suite.marker!r}")
    return problems + check_outcomes(evidence)


def check_outcomes(
    evidence: dict[str, Any], *, allow_skips: bool = False, require_pass: bool = True
) -> list[str]:
    """Check collected identities and outcome counts; release evidence never permits skips."""
    problems = []
    collected = node_ids(evidence.get("collected"))
    if collected is None:
        problems.append("collected test ids must be a nonempty list without duplicates")
    tests = evidence.get("tests")
    if not isinstance(tests, list) or any(
        not isinstance(test, dict) or test.get("outcome") not in ("passed", *NOT_PASSING)
        for test in tests
    ):
        problems.append("invalid test outcomes")
        tests = []
    executed = node_ids([test.get("nodeid") for test in tests])
    if executed is None or executed != collected:
        problems.append("test outcomes do not cover exactly the collected test ids")
    actual = dict.fromkeys(("passed", *NOT_PASSING), 0)
    for test in tests:
        actual[test["outcome"]] += 1
    counts = evidence.get("counts")
    if (
        not isinstance(counts, dict)
        or any(type(value) is not int or value < 0 for value in counts.values())
        or any(key not in actual for key in counts)
        or any(counts.get(key, 0) != value for key, value in actual.items())
    ):
        problems.append("summary counts do not match test outcomes")
    if require_pass and not actual["passed"]:
        problems.append("no tests ran")
    for outcome in NOT_PASSING:
        if actual[outcome] and not (allow_skips and outcome == "skipped"):
            problems.append(f"{actual[outcome]} {outcome}")
    return problems


def collect_suite(suite: Suite, repo: Path) -> tuple[set[str] | None, str | None]:
    """Re-collect a suite in a separate interpreter, returning ids or an actionable error."""
    with tempfile.TemporaryDirectory(prefix="etl-craft-collection-") as directory:
        output = Path(directory) / "nodes.json"
        env = dict(os.environ)
        env.pop("PYTEST_ADDOPTS", None)
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).with_name("collect_suite.py")),
                    suite.name,
                    str(output),
                ],
                cwd=repo,
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return None, f"cannot collect suite: {type(error).__name__}; run the full suite again"
        if result.returncode != 0:
            return (
                None,
                f"cannot collect suite (pytest exit {result.returncode}); run the full suite again",
            )
        try:
            nodes = node_ids(json.loads(output.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            nodes = None
        if nodes is None:
            return None, "suite collection returned no valid test ids; run the full suite again"
        return nodes, None


def check_collection(suite: Suite, evidence: dict[str, Any], repo: Path) -> list[str]:
    """Compare evidence with the suite on HEAD, allowing only declared platform differences."""
    platform = evidence.get("platform_key")
    if platform not in ("linux", "darwin", "win32"):
        return [f"unsupported evidence platform {platform!r}"]
    current, error = collect_suite(suite, repo)
    if current is None:
        return [error or "cannot collect suite"]
    all_platform_nodes = {node for nodes in suite.platform_only.values() for node in nodes}
    own_platform_nodes = set(suite.platform_only.get(sys.platform, ()))
    if not own_platform_nodes <= current:
        return ["declared platform tests are missing from suite collection"]
    expected = (current - all_platform_nodes) | set(suite.platform_only.get(platform, ()))
    recorded = node_ids(evidence.get("collected"))
    if recorded is None:
        return []
    problems = []
    if missing := expected - recorded:
        problems.append(f"missing tests from complete suite: {', '.join(sorted(missing))}")
    if extra := recorded - expected:
        problems.append(f"unexpected tests outside suite: {', '.join(sorted(extra))}")
    return problems


def check_suite(suite: Suite, version: str, directory: Path, repo: Path) -> SuiteResult:
    """Load and check one suite's evidence file."""
    result = SuiteResult(suite.name)
    path = directory / f"{suite.name}.json"
    if not path.is_file():
        result.problems.append(f"no evidence ({path.relative_to(repo)})")
        return result
    try:
        evidence = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        result.problems.append(f"unreadable evidence: {error}")
        return result
    if not isinstance(evidence, dict):
        result.problems.append("unreadable evidence: not a JSON object")
        return result
    result.problems.extend(check_evidence(suite, evidence, version, repo))
    if not result.problems:
        result.problems.extend(check_collection(suite, evidence, repo))
    if suite.wheel and evidence.get("wheel_sha256"):
        result.wheel_sha256 = str(evidence["wheel_sha256"])
    return result


def check_wheels(results: list[SuiteResult], wheel: Path | None) -> None:
    """Require every wheel-bound suite to have tested the same wheel, and ``wheel`` if given."""
    recorded = {result.wheel_sha256 for result in results if result.wheel_sha256}
    expected = sha256_of(wheel) if wheel is not None else None
    for result in results:
        if result.wheel_sha256 is None:
            continue
        if expected is not None and result.wheel_sha256 != expected:
            result.problems.append(f"tested a different wheel than {wheel}")
        elif expected is None and len(recorded) > 1:
            result.problems.append("wheel-bound suites tested different wheels")


def check_example(version: str, repo: Path, wheel: Path | None) -> SuiteResult:
    """Require complete demo evidence bound to the pinned commit and release wheel."""
    result = SuiteResult("example-support-insights")
    pin = repo / "release/example.toml"
    path = evidence_dir(version, repo) / "example-support-insights.json"

    documents = []
    for file, parse in ((pin, tomllib.loads), (path, json.loads)):
        try:
            documents.append(parse(file.read_text(encoding="utf-8")))
        except (OSError, ValueError) as error:
            result.refuse(
                file,
                "document",
                str(error),
                "a readable manifest document",
                "restore the pin or copy complete candidate evidence",
            )
            return result
    config, manifest = documents
    if not isinstance(manifest, dict):
        result.refuse(
            path, "document", manifest, "a JSON object", "copy a complete candidate manifest"
        )
        return result
    commit = config.get("commit")
    if not isinstance(commit, str) or re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        result.refuse(
            pin, "commit", commit, "a lowercase 40-hex commit", "pin the tested demo commit"
        )
    if manifest.get("demo_commit") != commit:
        result.refuse(
            path,
            "demo_commit",
            manifest.get("demo_commit"),
            str(commit),
            "rerun the demo at the pinned commit",
        )
    if wheel is None or not wheel.is_file():
        result.refuse(
            path,
            "wheel_sha256",
            manifest.get("wheel_sha256"),
            "the release wheel's SHA-256",
            "pass the candidate file with --wheel",
        )
    else:
        expected_hash = sha256_of(wheel)
        if manifest.get("wheel_sha256") != expected_hash:
            result.refuse(
                path,
                "wheel_sha256",
                manifest.get("wheel_sha256"),
                expected_hash,
                "rerun the demo against the release wheel",
            )
        wheel_time = datetime.fromtimestamp(wheel.stat().st_mtime, UTC)
        try:
            start = datetime.fromisoformat(manifest["started_at"])
            end = datetime.fromisoformat(manifest["ended_at"])
            valid = start.utcoffset() == end.utcoffset() == UTC.utcoffset(
                None
            ) and wheel_time <= start <= end <= datetime.now(UTC)
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            result.refuse(
                path,
                "started_at/ended_at",
                [manifest.get("started_at"), manifest.get("ended_at")],
                f"UTC times with {wheel_time.isoformat()} <= start <= end <= now",
                "preserve the wheel build mtime and rerun the demo after building it",
            )
    check_example_inventory(config, manifest, (pin, path), result)
    return result


def check_example_inventory(
    config: dict[str, Any], manifest: dict[str, Any], paths: tuple[Path, Path], result: SuiteResult
) -> None:
    """Check the exact inventory and the measurements and links of each result."""
    pin, path = paths
    for group in ("checks", "scenarios"):
        expected = node_ids(config.get(group))
        if expected is None:
            result.refuse(
                pin,
                group,
                config.get(group),
                "nonempty unique ids",
                "add the S8.F/S8.H ids alongside their producing checks before releasing",
            )
            continue
        entries = manifest.get(group)
        if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
            result.refuse(
                path, group, entries, "a list of result objects", "copy complete demo evidence"
            )
            continue
        actual = node_ids([entry.get("id") for entry in entries])
        if actual != expected:
            result.refuse(
                path,
                group,
                [entry.get("id") for entry in entries],
                f"exactly {sorted(expected)!r} without duplicates",
                "rerun the complete inventory",
            )
        for entry in entries:
            field = f"{group}[{entry.get('id')!r}]"
            counts = entry.get("counts")
            links = entry.get("evidence")
            if entry.get("outcome") != "passed":
                result.refuse(
                    path,
                    field + ".outcome",
                    entry.get("outcome"),
                    "'passed'",
                    "fix the check and rerun the demo",
                )
            if (
                not isinstance(counts, dict)
                or not counts
                or any(
                    not key or type(value) is not int or value < 0 for key, value in counts.items()
                )
            ):
                result.refuse(
                    path,
                    field + ".counts",
                    counts,
                    "nonempty named nonnegative integer counts",
                    "record the check's measured counts",
                )
            if (
                not isinstance(links, list)
                or not links
                or any(
                    not isinstance(link, str) or re.fullmatch(r"https://[^\s/]+/\S+", link) is None
                    for link in links
                )
            ):
                result.refuse(
                    path,
                    field + ".evidence",
                    links,
                    "nonempty HTTPS evidence links",
                    "upload evidence and record its links",
                )


def check(
    version: str,
    repo: Path,
    suites: dict[str, Suite],
    wheel: Path | None = None,
) -> list[SuiteResult]:
    """Check every suite's evidence for ``version`` and return one result per suite."""
    if is_alpha(version):
        return []
    directory = evidence_dir(version, repo)
    results = [check_suite(suite, version, directory, repo) for suite in suites.values()]
    results.append(check_example(version, repo, wheel))
    status = git(
        repo,
        "status",
        "--porcelain",
        "--untracked-files=all",
        "--",
        ".",
        ":(exclude)release/evidence",
    )
    if status.returncode != 0 or status.stdout.strip():
        for result in results:
            result.problems.append(
                "release working tree has uncommitted changes; commit them before checking HEAD"
            )
    check_wheels(results, wheel)
    return results


def report(results: list[SuiteResult], version: str) -> str:
    """Render the per-suite verdicts and the overall decision."""
    lines = [f"release gate for {version}"]
    if is_alpha(version) and not results:
        lines.append("  alpha release: no cloud evidence required")
    for result in results:
        if result.ok:
            lines.append(f"  OK    {result.suite}")
        else:
            lines.append(f"  FAIL  {result.suite}: {'; '.join(result.problems)}")
    releasable = all(result.ok for result in results)
    lines.append("releasable" if releasable else "not releasable")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the gate and return 0 when releasable, 1 when not."""
    parser = argparse.ArgumentParser(description="Check release evidence for every suite.")
    parser.add_argument("--version", help="the version to release (default: pyproject.toml)")
    parser.add_argument("--wheel", type=Path, help="the wheel being released")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT, help="repository root")
    parser.add_argument(
        "--check-branch",
        help="verify release/<version> ref, pyproject.toml version, and main ancestry",
    )
    parser.add_argument(
        "--main-ref",
        default="origin/main",
        help="git ref that HEAD must be an ancestor of (default: origin/main)",
    )
    parser.add_argument(
        "--github-output",
        type=Path,
        help="append version, is_alpha and is_prerelease outputs to this file",
    )
    parser.add_argument(
        "--changelog-section",
        help="extract the CHANGELOG.md section for VERSION and print or write it",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="file to write --changelog-section output to (default: stdout)",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    repo = args.repo.resolve()
    if args.check_branch is not None:
        version, problems = check_release_branch(args.check_branch, repo, args.main_ref)
        if problems or version is None:
            for problem in problems:
                print(f"FAIL: {problem}", file=sys.stderr)
            return 1
        if args.github_output is not None:
            with args.github_output.open("a", encoding="utf-8") as handle:
                handle.write(f"version={version}\n")
                handle.write(f"is_alpha={'true' if is_alpha(version) else 'false'}\n")
                handle.write(f"is_prerelease={'true' if is_prerelease(version) else 'false'}\n")
        print(f"release branch ok: {version}")
        return 0
    if args.changelog_section is not None:
        try:
            section = extract_changelog_section(repo / "CHANGELOG.md", args.changelog_section)
        except (OSError, ValueError) as error:
            print(error, file=sys.stderr)
            return 1
        if args.output is not None:
            args.output.write_text(section, encoding="utf-8")
        else:
            print(section, end="")
        return 0

    version = args.version or project_version(repo)
    suites = load_suites(repo / "release" / "required-suites.toml")
    results = check(version, repo, suites, args.wheel)
    print(report(results, version))
    return 0 if all(result.ok for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
