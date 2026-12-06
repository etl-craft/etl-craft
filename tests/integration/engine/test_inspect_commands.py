"""``list``, ``graph``, ``steps`` and ``history`` on the command line, both Engine DBs."""

import csv
import logging
import shlex

import pytest
import yaml
from sqlalchemy import text

from etl_craft.cli import main
from etl_craft.core.errors import ExitCode
from etl_craft.engine import transitions
from fixtures.auth import service_token
from fixtures.metadata import (
    add_dependency,
    add_pipeline,
    add_pipeline_dependency,
    add_task,
    start_run,
    task_run,
)


@pytest.fixture(autouse=True)
def restore_logger():
    logger = logging.getLogger("etl_craft")
    handlers, level = list(logger.handlers), logger.level
    yield
    logger.handlers[:] = handlers
    logger.setLevel(level)


@pytest.fixture
def project(engine_db, tmp_path, monkeypatch):
    monkeypatch.setenv("ETL_CRAFT_TOKEN", service_token(engine_db.engine))
    """Pipelines UP and SALES, with dependencies of every kind and two runs of SALES."""
    profile = engine_db.config.engine
    schema = "public" if profile.jdbc_url.startswith("jdbc:postgresql") else "main"
    block = {"Jdbc_url": profile.jdbc_url, "Schema": schema}
    if profile.auth_mode != "NONE":
        block |= {
            "User": profile.user,
            "Auth_mode": profile.auth_mode,
            "Secret": profile.secret_var,
        }
    root = (engine_db.config.config_path or tmp_path / "craft-connector.yml").parent
    raw = {
        "Secrets": {"Source_type": "ENVIRONMENT"},
        "Orchestration": {"Project": "default"},
        "Engine": {"dev": block},
    }
    (root / "craft-connector.yml").write_text(yaml.safe_dump(raw, sort_keys=False), "utf-8")
    monkeypatch.chdir(root)
    engine = engine_db.engine
    ids = {}
    with engine.begin() as conn:
        ids["UP"] = add_pipeline(conn, "UP")
        ids["publish"] = add_task(conn, ids["UP"], "publish")
        ids["SALES"] = add_pipeline(conn, "SALES", refresh_type="INCREMENTAL", sla_in_hours=2)
        ids["extract"] = add_task(
            conn, ids["SALES"], "extract", "PYTHON", SCRIPT_FILE="python_scripts/x.py"
        )
        ids["load"] = add_task(
            conn, ids["SALES"], "load", SQL_ACTION="SCD1_MERGE", TARGET_OBJECT="s.orders"
        )
        ids["alert"] = add_task(conn, ids["SALES"], "alert", "ALERT")
        add_dependency(conn, ids["SALES"], ids["load"], ids["extract"])
        add_dependency(conn, ids["SALES"], ids["load"], ids["publish"], upstream_pipeline=ids["UP"])
        add_dependency(conn, ids["SALES"], ids["alert"], ids["load"], "FAILURE")
        add_pipeline_dependency(conn, ids["SALES"], ids["UP"])
        first = start_run(conn, ids["SALES"])
        task_run(conn, ids["extract"], first, "SUCCESS", 10)
        transitions.finalize_pipeline_run(conn, first, "SUCCESS", sla_in_hours=2)
        ids["second"] = start_run(conn, ids["SALES"])
        failed = task_run(conn, ids["extract"], ids["second"], "IN-PROGRESS")
        transitions.finish_task_run(conn, failed, status="FAILED", error_message="source down")
        labels = conn.execute(
            text(
                "SELECT pr.RUN_LABEL AS run_label, tr.TASK_RUN_LABEL AS task_run_label "
                "FROM AUD_TASK_RUN_LOG tr JOIN AUD_PIPELINES_RUN_LOG pr "
                "ON pr.PIPELINE_RUN_ID=tr.PIPELINE_RUN_ID WHERE tr.TASK_RUN_ID=:id"
            ),
            {"id": failed},
        ).one()
        ids.update(
            second_label=labels.run_label, failed_run=failed, failed_label=labels.task_run_label
        )
    return ids


def run(capsys, *args):
    code = main(list(args))
    return code, capsys.readouterr().out


def test_list(project, capsys):
    code, out = run(capsys, "pipelines")
    assert code == ExitCode.SUCCESS
    reader = csv.DictReader(out.splitlines(), delimiter="\t")
    assert reader.fieldnames[0] == "PIPELINE_CODE"
    pipelines = {row["PIPELINE_CODE"]: row for row in reader}
    assert set(pipelines) == {"SALES", "UP"}
    for name, refresh, sla in (("SALES", "INCREMENTAL", "2.0"), ("UP", "FULL", "")):
        row = pipelines[name]
        assert row["PIPELINE_NAME"] == name
        assert row["REFRESH_TYPE"] == refresh
        assert row["SLA_IN_HOURS"] == sla
        assert row["RUN_SCHEDULE"] == row["TAGS"] == row["PAUSED"] == ""
    assert pipelines["SALES"]["LAST_RUN_ID"] == str(project["second"])
    assert shlex.split(pipelines["SALES"]["RUN_LABEL"]) == [project["second_label"]]
    assert pipelines["UP"]["LAST_RUN_ID"] == pipelines["UP"]["RUN_LABEL"] == ""
    assert run(capsys, "pause", "--pipeline-code", "UP", "--reason", "source down")[0] == 0
    code, out = run(capsys, "pipelines")
    pipelines = {
        row["PIPELINE_CODE"]: row for row in csv.DictReader(out.splitlines(), delimiter="\t")
    }
    assert pipelines["UP"]["PAUSED"].startswith("paused (DRAIN) since ")
    assert pipelines["UP"]["PAUSED"].endswith(": source down")


def test_graph(project, capsys):
    code, out = run(capsys, "graph", "--pipeline-code", "SALES")
    assert code == ExitCode.SUCCESS
    assert out.splitlines() == [
        "Pipeline SALES",
        "Waves, the order that is always safe:",
        "  1: extract",
        "  2: load",
        "  3: alert",
        "Task dependencies:",
        "  alert <- load (FAILURE)",
        "  load <- UP.publish (SUCCESS)",
        "  load <- extract (SUCCESS)",
        "Pipeline dependencies:",
        "  UP (SUCCESS)",
    ]


def test_graph_json_names_each_tasks_kind_for_its_icon(project, capsys):
    import json

    code, out = run(capsys, "graph", "--pipeline-code", "SALES", "--format", "json")
    assert code == ExitCode.SUCCESS
    assert json.loads(out)["kinds"] == {
        "extract": {"handler": "PYTHON", "detail": "INGESTION"},
        "load": {"handler": "SQL", "detail": "SCD1_MERGE"},
        "alert": {"handler": "ALERT", "detail": None},
    }


def test_steps(project, capsys):
    code, out = run(capsys, "steps", "--pipeline-code", "SALES")
    assert code == ExitCode.SUCCESS
    assert out.splitlines() == [
        "TASK_CODE\tSTATUS\tHANDLER\tTASK_TYPE\tRUN_CONDITION\tPARAMETERS",
        "alert\tNOT-RUN\tALERT\tETL\tload.FAILED\t",
        "extract\tFAILED\tPYTHON\tETL\t\tSCRIPT_FILE=python_scripts/x.py, SCRIPT_KIND=INGESTION",
        "load\tNOT-RUN\tSQL\tETL\textract.SUCCESS AND UP.publish.SUCCESS\t"
        "SQL_ACTION=SCD1_MERGE, TARGET_OBJECT=s.orders",
    ]


def test_history(project, capsys):
    code, out = run(capsys, "history", "--pipeline-code", "SALES", "--all")
    lines = out.splitlines()
    assert code == ExitCode.SUCCESS
    reader = csv.DictReader(lines, delimiter="\t")
    assert reader.fieldnames[0] == "PIPELINE_CODE"
    assert {
        "PIPELINE_CODE",
        "PIPELINE_RUN_ID",
        "STATUS",
        "RUN_DATE",
        "START_DATE",
        "END_DATE",
        "SLA_STATUS",
        "STARTED_BY",
        "STARTED_BY_KIND",
        "ENDED_BY",
        "ENDED_BY_KIND",
    } <= set(reader.fieldnames)
    history = list(reader)
    assert history[0]["PIPELINE_RUN_ID"] == str(project["second"])
    assert shlex.split(history[0]["RUN_LABEL"]) == [project["second_label"]]
    assert [row["STATUS"] for row in history] == ["IN-PROGRESS", "SUCCESS"]
    assert history[1]["SLA_STATUS"] == "MET"

    code, out = run(
        capsys, "history", "--pipeline-code", "SALES", "--task-code", "extract", "--limit", "1"
    )
    lines = out.splitlines()
    assert len(lines) == 2
    reader = csv.DictReader(lines, delimiter="\t")
    assert reader.fieldnames[0] == "PIPELINE_RUN_ID"
    entry = next(reader)
    assert entry["PIPELINE_RUN_ID"] == str(project["second"])
    assert shlex.split(entry["RUN_LABEL"]) == [project["second_label"]]
    assert entry["TASK_RUN_ID"] == str(project["failed_run"])
    assert shlex.split(entry["TASK_RUN_LABEL"]) == [project["failed_label"]]
    assert entry["STATUS"] == "FAILED"
    assert entry["ATTEMPTS"] == "1"
    assert entry["ERROR_MESSAGE"] == "source down"
    assert run(capsys, "history", "--pipeline-code", "UP", "--all") == (
        ExitCode.SUCCESS,
        "(no runs yet)\n",
    )


def test_unknown_codes_and_limits_are_named(project, capsys):
    assert main(["graph", "--pipeline-code", "SALE"]) == ExitCode.METADATA
    assert "did you mean: SALES" in capsys.readouterr().err
    assert main(["history", "--pipeline-code", "SALES", "--task-code", "lod"]) == ExitCode.METADATA
    assert main(["history", "--pipeline-code", "SALES", "--limit", "0"]) == ExitCode.USAGE


def test_history_json_names_each_runs_bundle_and_metadata_version(project, capsys):
    import json

    code, out = run(capsys, "history", "--pipeline-code", "SALES", "--all", "--format", "json")
    assert code == ExitCode.SUCCESS
    listed = {entry["pipeline_run_id"]: entry for entry in json.loads(out)["entries"]}
    code, out = run(
        capsys,
        "status",
        "--pipeline-code",
        "SALES",
        "--run-id",
        str(project["second"]),
        "--format",
        "json",
    )
    assert code == ExitCode.SUCCESS
    run_document = json.loads(out)["run"]
    assert run_document["metadata_version"]
    entry = listed[project["second"]]
    assert (entry["bundle_id"], entry["metadata_version"]) == (
        run_document["bundle_id"],
        run_document["metadata_version"],
    )
