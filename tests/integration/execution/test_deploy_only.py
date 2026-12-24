"""S7.BX: deploy --only code, --only connector, and default both."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from sqlalchemy import text

from etl_craft.config import load_config
from etl_craft.core.actor import Actor
from etl_craft.core.enums import ActionName, ActorKind, ApiRole
from etl_craft.core.enums_config import PublishedPart
from etl_craft.core.errors import PermissionDeniedError
from etl_craft.engine.bundles import Bundle
from etl_craft.engine.project_files import collect
from etl_craft.services.operations import OperationContext
from etl_craft.services.operations.actions import invoke
from etl_craft.services.operations.deploy import DeployInput


def _add_row(folder: Path, name: str, **values: str) -> None:
    path = folder / name
    with path.open() as stream:
        header = next(csv.reader(stream))
    with path.open("a", newline="") as stream:
        csv.writer(stream, lineterminator="\n").writerow([values.get(c, "") for c in header])


def _python_task(folder: Path, code: str) -> None:
    _add_row(
        folder,
        "tasks.csv",
        PIPELINE_CODE="P",
        TASK_CODE=code,
        TASK_TYPE="ETL",
        HANDLER="PYTHON",
        ACTIVE_FLAG="Y",
    )
    for name, value in (("SCRIPT_FILE", "python_scripts/load.py"), ("SCRIPT_KIND", "INGESTION")):
        _add_row(
            folder,
            "task_parameters.csv",
            PIPELINE_CODE="P",
            TASK_CODE=code,
            PARAMETER_NAME=name,
            PARAMETER_VALUE=value,
            ACTIVE_FLAG="Y",
        )


@pytest.fixture
def scene(cli_project):
    p = cli_project
    raw = yaml.safe_load(p.config.config_path.read_text())
    raw["Artifacts"] = {"Store": (p.config.project_dir / "artifacts").as_uri()}
    p.config.config_path.write_text(yaml.safe_dump(raw, sort_keys=False))
    p.config = load_config(p.config.config_path)
    code, output = p.run("config", "export")
    assert code == 0, output
    return p, p.config.project_dir / "config"


def _deployed(p, *args):
    code, output = p.run("deploy", *args, "--format", "json")
    return code, json.loads(
        output[output.index("\n{") + 1 :] if not output.startswith("{") else output
    )


def _bundle_row(project, bundle_id: str):
    with project.engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT PUBLISHED_PART AS published_part, CREATED_BY AS created_by "
                "FROM AUD_PROJECT_BUNDLES WHERE BUNDLE_ID = :bid"
            ),
            {"bid": bundle_id},
        ).one()


def test_code_only_without_published_connector_is_refused(cli_project):
    p = cli_project
    # Create a fresh project with Artifacts.Store and no published bundles yet.
    raw = yaml.safe_load(p.config.config_path.read_text())
    raw["Artifacts"] = {"Store": (p.config.project_dir / "artifacts").as_uri()}
    raw["Orchestration"]["Project"] = "fresh_no_connector"
    p.config.config_path.write_text(yaml.safe_dump(raw, sort_keys=False))
    p.config = load_config(p.config.config_path)
    from etl_craft.core.actor import SYSTEM_ACTOR, acting_as

    with acting_as(SYSTEM_ACTOR), p.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO CFG_PROJECTS (PROJECT_CODE, PROJECT_NAME, DEFAULT_POOL) "
                "VALUES ('fresh_no_connector', 'fresh_no_connector', 'default')"
            )
        )
    code, output = p.run("deploy", "--only", "code")
    assert code != 0
    assert "no published connector" in output
    assert "etl-craft deploy --only connector" in output


def test_three_deploy_modes_and_connector_left_unchanged(scene):
    p, folder = scene
    # 1. Plain deploy publishes both code and connector.
    code, both = _deployed(p)
    assert code == 0, both
    assert both["published_part"] == PublishedPart.BOTH
    row = _bundle_row(p, both["bundle_id"])
    assert row.published_part == PublishedPart.BOTH
    assert row.created_by

    # 2. Code-only deploy ignores local craft-connector.yml changes and reports unchanged.
    raw = yaml.safe_load(p.config.config_path.read_text())
    original_retries = raw.get("Orchestration", {}).get("Retries")
    raw.setdefault("Orchestration", {})["Retries"] = (original_retries or 0) + 7
    p.config.config_path.write_text(yaml.safe_dump(raw, sort_keys=False))
    _python_task(folder, "code_only_task")

    plan_rc, plan_out = p.run("deploy", "--only", "code", "--plan")
    assert plan_rc == 0, plan_out
    assert "connector left unchanged" in plan_out

    code_rc, code_out = p.run("deploy", "--only", "code")
    assert code_rc == 0, code_out
    assert "connector left unchanged" in code_out

    with p.engine.connect() as conn:
        latest_id = conn.execute(
            text(
                "SELECT BUNDLE_ID AS bid FROM AUD_PROJECT_BUNDLES "
                "ORDER BY CREATED_AT DESC, BUNDLE_ID DESC LIMIT 1"
            )
        ).scalar_one()
        latest = Bundle.load(conn, latest_id)
    assert latest.published_part == PublishedPart.CODE
    assert latest.created_by
    pinned = latest.config(load_config(p.config.config_path))
    assert pinned.retries == original_retries

    # 3. Connector-only deploy updates connector settings and preserves deployed code.
    conn_rc, conn_done = _deployed(p, "--only", "connector")
    assert conn_rc == 0, conn_done
    assert conn_done["published_part"] == PublishedPart.CONNECTOR
    conn_row = _bundle_row(p, conn_done["bundle_id"])
    assert conn_row.published_part == PublishedPart.CONNECTOR
    with p.engine.connect() as conn:
        after_conn = Bundle.load(conn, conn_done["bundle_id"])
    assert "config/tasks.csv" in after_conn.files
    assert after_conn.config(load_config(p.config.config_path)).retries == (
        (original_retries or 0) + 7
    )


def test_connector_contract_change_requires_admin_in_connector_only_mode(scene):
    p, _folder = scene
    code, both = _deployed(p)
    assert code == 0, both

    raw = yaml.safe_load(p.config.config_path.read_text())
    raw["Orchestration"]["Task_timeout_seconds"] = 999
    for val in raw["Warehouse"].values():
        if isinstance(val, dict) and "Schema" in val:
            val["Schema"] = "changed_schema"
    p.config.config_path.write_text(yaml.safe_dump(raw, sort_keys=False))

    files = collect(p.config.project_dir, only=PublishedPart.CONNECTOR)
    dev_ctx = OperationContext(
        engine=p.engine,
        config=p.config,
        role=ApiRole.DEVELOPER,
        actor=Actor("dev-user", ActorKind.USER),
        project=p.config.project,
    )
    with pytest.raises(PermissionDeniedError):
        invoke(dev_ctx, ActionName.DEPLOY, DeployInput(files=files, only=PublishedPart.CONNECTOR))


def test_pre_migration_null_published_part_reads_as_both(scene):
    p, _folder = scene
    code, both = _deployed(p)
    assert code == 0, both
    with p.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT b.BUNDLE_ID AS bundle_id, b.MANIFEST AS manifest, "
                "NULL AS published_part, b.CREATED_BY AS created_by, "
                "b.CREATED_AT AS created_at, p.PROJECT_CODE AS project_code "
                "FROM AUD_PROJECT_BUNDLES b JOIN CFG_PROJECTS p ON p.PROJECT_ID = b.PROJECT_ID "
                "WHERE b.BUNDLE_ID = :bid"
            ),
            {"bid": both["bundle_id"]},
        ).one()

        class _FakeResult:
            def one_or_none(self):
                return row

        with patch.object(conn, "execute", return_value=_FakeResult()):
            legacy = Bundle.load(conn, both["bundle_id"])
    assert legacy.published_part == PublishedPart.BOTH
