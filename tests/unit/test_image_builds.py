"""The image builds stop when they are given two different etl-craft versions.

Each test runs the Dockerfile's own RUN command with stand-ins for pip, uv and etl-craft, so no
image is built.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
WHEEL = "etl_craft-1.2.0-py3-none-any.whl"
OLD_WHEEL = "etl_craft-1.1.0-py3-none-any.whl"


def _run_step(dockerfile: str, contains: str, folder: Path, stand_ins: dict[str, str], **env: str):
    """Run the one RUN command of ``dockerfile`` that has ``contains`` in it, inside ``folder``."""
    lines = (ROOT / dockerfile).read_text(encoding="utf-8").replace("\\\n", "").splitlines()
    (command,) = [line for line in lines if line.startswith("RUN ") and contains in line]
    command = re.sub(r"^RUN( +--mount=\S+)* +", "", command).replace("/tmp/uv ", "uv ")
    programs = folder / "programs"
    programs.mkdir()
    for name, script in stand_ins.items():
        (programs / name).write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        (programs / name).chmod(0o755)
    return subprocess.run(
        ["sh", "-c", command],
        cwd=folder,
        env={"PATH": f"{programs}:/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("wheels", "found"),
    [([WHEEL], None), ([], "none"), ([OLD_WHEEL], OLD_WHEEL), ([OLD_WHEEL, WHEEL], OLD_WHEEL)],
    ids=["matching", "missing", "older", "two"],
)
def test_the_published_image_takes_only_the_wheel_of_the_checked_out_version(
    tmp_path, wheels, found
):
    for wheel in wheels:
        (tmp_path / wheel).touch()

    step = _run_step(
        "Dockerfile",
        "uv export",
        tmp_path,
        {"pip": "", "uv": 'if [ "$1" = version ]; then echo 1.2.0; fi'},
    )

    if found is None:
        assert (step.returncode, step.stderr) == (0, "")
    else:
        assert step.returncode == 1
        assert f"dist/ must hold one wheel, {WHEEL}; found: {found}" in step.stderr
        assert "make build" in step.stderr


@pytest.mark.parametrize("requested", ["1.2.0", "1.1.0"])
def test_a_project_image_refuses_another_version_than_its_base_image(tmp_path, requested):
    (tmp_path / "installed").write_text("1.2.0", encoding="utf-8")

    step = _run_step(
        "docs/deploying/Dockerfile",
        "ETL_CRAFT_REQUIREMENT",
        tmp_path,
        {
            "etl-craft": 'echo "etl-craft $(cat installed)"',
            "uv": f"printf {requested} > installed",
        },
        ETL_CRAFT_REQUIREMENT=f"etl-craft[duckdb]=={requested}",
    )

    if requested == "1.2.0":
        assert (step.returncode, step.stderr) == (0, "")
    else:
        assert step.returncode == 1
        assert step.stderr == (
            "BASE_IMAGE has etl-craft 1.2.0, but ETL_CRAFT_REQUIREMENT "
            "(etl-craft[duckdb]==1.1.0) installs etl-craft 1.1.0. Use the same version in both.\n"
        )
