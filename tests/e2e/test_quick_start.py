"""The Quick Start, built and run as written, from the built wheel installed with pip.

Every fenced block of ``docs/quick-start.md`` with a ``title`` is written to that path in an
empty folder. Every line of its ``bash`` blocks that runs ``etl-craft`` then runs there, in
order: ``export NAME=$(etl-craft ...)`` sets ``NAME`` to the command's stdout, and
``etl-craft controller`` starts in the background and must serve the UI's sign-in page. Every
line of the page's untitled ``text`` blocks must be in stdout. With ``ETL_CRAFT_E2E_WAREHOUSE``
naming another warehouse it is skipped, as its warehouse is DuckDB.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import textwrap
import time
import urllib.error
import urllib.request

import pytest

from fixtures.demo import REPO, installed_cli
from fixtures.terminal import login_answers, setup_answers, terminal_run

pytestmark = [pytest.mark.e2e_pip, pytest.mark.timeout(900)]

PAGE = REPO / "docs" / "quick-start.md"
BLOCK = re.compile(r'^( *)```(\w+)(?: title="([^"]+)")?\n(.*?)^\1```', re.MULTILINE | re.DOTALL)
EXPORT = re.compile(r"^export (\w+)=\$\((.+)\)$")


def blocks() -> list[tuple[str, str | None, str]]:
    """Return the page's fenced blocks as (kind, title, dedented body)."""
    text = PAGE.read_text(encoding="utf-8")
    return [(kind, title, textwrap.dedent(body)) for _, kind, title, body in BLOCK.findall(text)]


def commands() -> list[str]:
    return [
        line.split("#")[0].strip()
        for kind, _, body in blocks()
        if kind == "bash"
        for line in body.splitlines()
        if line.strip().startswith(("etl-craft ", "export "))
    ]


def test_the_page_builds_a_project_from_nothing():
    files = [title for _, title, _ in blocks() if title]
    assert "craft-connector.yml" in files
    assert any(name.startswith("config/") for name in files)
    assert commands()[:3] == ["etl-craft setup", "etl-craft login", "etl-craft deploy"]
    assert commands()[-1] == "etl-craft controller"
    assert not any("git clone" in body or "docker" in body for _, _, body in blocks())


def serves_signin(controller: subprocess.Popen[bytes], log: str) -> None:
    deadline = time.monotonic() + 60
    while True:
        assert controller.poll() is None, log
        try:
            with urllib.request.urlopen("http://localhost:8730/ui/signin", timeout=2) as reply:
                assert reply.status == 200
                return
        except urllib.error.URLError:
            assert time.monotonic() < deadline, "controller never served /ui/signin"
            time.sleep(0.2)


def test_the_quick_start_runs_as_written(tmp_path):
    only = os.environ.get("ETL_CRAFT_E2E_WAREHOUSE")
    if only not in (None, "duckdb"):
        pytest.skip(f"the Quick Start's warehouse is DuckDB; this run covers {only}")
    cli = installed_cli("pip", tmp_path / "venvs", extras="duckdb,ui")
    project = tmp_path / "hello"
    for _, title, body in blocks():
        if title:
            path = project / title
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
    environment = {**os.environ, "XDG_CONFIG_HOME": str(tmp_path / "person")}
    environment.pop("ETL_CRAFT_TOKEN", None)
    printed = []
    for line in commands():
        exported = EXPORT.match(line)
        argv = shlex.split(exported.group(2) if exported else line)
        argv[0] = str(cli)
        if argv[1:] == ["controller"]:
            log = project / "controller.log"
            with log.open("w") as out:
                controller = subprocess.Popen(
                    argv, cwd=project, env=environment, stdout=out, stderr=out
                )
                try:
                    serves_signin(controller, log.read_text())
                finally:
                    controller.terminate()
                    controller.wait(timeout=60)
            assert controller.returncode == 0, log.read_text()
            continue
        if argv[1:2] in (["setup"], ["login"]):
            done = terminal_run(
                argv,
                cwd=project,
                env=environment,
                answers=setup_answers() if argv[1] == "setup" else login_answers(),
            )
        else:
            done = subprocess.run(
                argv, cwd=project, env=environment, capture_output=True, text=True, timeout=600
            )
        assert done.returncode == 0, (line, done.stdout[-3000:], done.stderr[-3000:])
        printed.append(done.stdout)
        if exported:
            environment[exported.group(1)] = done.stdout.strip()
    output = "\n".join(printed)
    for kind, title, body in blocks():
        if kind == "text" and not title:
            for shown in body.splitlines():
                assert shown in output, shown
    assert (project / "catalog" / "index.html").is_file()
