"""Config files, validate refusals, AUD_LOAD_RULE_COUNTS, status/explain and --param ROW_LIMIT."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from sqlalchemy import text

from etl_craft.cli import main
from etl_craft.config import load_config
from etl_craft.core.actor import Actor, ActorKind, acting_as
from etl_craft.core.errors import ExitCode, MetadataFileError
from etl_craft.services.config_files import export_config, read_config_files, sync_config
from fixtures.auth import service_token

ALICE = Actor("github:alice", ActorKind.USER)


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def _make_project(tmp_path: Path, engine_db, warehouse_url: str) -> Path:
    root = tmp_path / "proj"
    (root / "sql_scripts").mkdir(parents=True)
    (root / "config").mkdir(parents=True)
    eng = engine_db.config.engine
    jdbc_url = eng.jdbc_url
    if engine_db.engine.dialect.name == "sqlite" and engine_db.engine.url.database:
        jdbc_url = f"jdbc:sqlite:{engine_db.engine.url.database}"
    extra_eng = ""
    if eng.user:
        extra_eng += f'\n    User: "{eng.user}"'
    if eng.auth_mode != "NONE":
        extra_eng += f'\n    Auth_mode: "{eng.auth_mode}"'
    else:
        extra_eng += "\n    Auth_mode: NONE"
    if "secret_var" in eng.extra:
        extra_eng += f'\n    Secret: "{eng.extra["secret_var"]}"'
    schema = eng.schema or "main"
    (root / "craft-connector.yml").write_text(
        f"""
Secrets:
  Source_type: ENVIRONMENT
  Profile: dev
Orchestration:
  Project: default
Engine:
  dev:
    Jdbc_url: "{jdbc_url}"
    Schema: "{schema}"{extra_eng}
Warehouse:
  dev:
    Jdbc_url: "{warehouse_url}"
    Auth_mode: NONE
    Schema: main
Artifacts:
  dev:
    Store: "file://{(root / "artifacts").as_posix()}"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    _write_csv(
        root / "config" / "pipelines.csv",
        ["PIPELINE_CODE", "PIPELINE_NAME", "REFRESH_TYPE", "ACTIVE_FLAG"],
        [["SALES", "Sales", "INCREMENTAL", "Y"]],
    )
    _write_csv(
        root / "config" / "tasks.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "TASK_TYPE",
            "HANDLER",
            "TARGET_SCHEMA_NAME",
            "TARGET_TABLE_NAME",
            "ACTIVE_FLAG",
        ],
        [
            ["SALES", "setup_orders", "ETL", "SQL", "main", "orders", "Y"],
            ["SALES", "load_orders", "ETL", "SQL", "main", "orders", "Y"],
            ["SALES", "py_task", "ETL", "PYTHON", "", "", "Y"],
        ],
    )
    _write_csv(
        root / "config" / "task_parameters.csv",
        ["PIPELINE_CODE", "TASK_CODE", "PARAMETER_NAME", "PARAMETER_VALUE", "ACTIVE_FLAG"],
        [
            ["SALES", "setup_orders", "SQL_ACTION", "SETUP_TABLE", "Y"],
            ["SALES", "setup_orders", "SETUP_FOR", "SCD1_MERGE", "Y"],
            ["SALES", "load_orders", "SQL_ACTION", "SCD1_MERGE", "Y"],
            ["SALES", "load_orders", "MERGE_KEY", "id", "Y"],
            ["SALES", "load_orders", "MERGE_COMPARE_COLUMNS", "order_date|city", "Y"],
            [
                "SALES",
                "load_orders",
                "SELECT_QUERY",
                "SELECT CAST(1 AS BIGINT) AS id, '05/06/2026' AS order_date, 'Bengaluru' AS city",
                "Y",
            ],
            ["SALES", "py_task", "SCRIPT_FILE", "python_scripts/noop.py", "Y"],
            ["SALES", "py_task", "SCRIPT_KIND", "UTILITY", "Y"],
        ],
    )
    (root / "python_scripts").mkdir(parents=True)
    (root / "python_scripts" / "noop.py").write_text(
        "def run(context):\n    return None\n", encoding="utf-8"
    )
    _write_csv(
        root / "config" / "tables.csv",
        ["SCHEMA_NAME", "TABLE_NAME", "ACTIVE_FLAG"],
        [["main", "orders", "Y"]],
    )
    _write_csv(
        root / "config" / "columns.csv",
        [
            "SCHEMA_NAME",
            "TABLE_NAME",
            "COLUMN_NAME",
            "DATA_TYPE",
            "COLUMN_POSITION",
            "IS_NULLABLE",
            "ACTIVE_FLAG",
        ],
        [
            ["main", "orders", "id", "BIGINT", "1", "N", "Y"],
            ["main", "orders", "order_date", "DATE", "2", "N", "Y"],
            ["main", "orders", "city", "VARCHAR(5)", "3", "Y", "Y"],
        ],
    )
    return root


def test_load_rules_csv_deploy_export_and_typed_history(engine_db, tmp_path):
    engine = engine_db.engine
    root = _make_project(tmp_path, engine_db, f"jdbc:duckdb:{tmp_path / 'wh.duckdb'}")
    _write_csv(
        root / "config" / "load_rules.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "COLUMN_NAME",
            "PROBLEM",
            "ACTION",
            "ROW_LIMIT",
            "DATE_FORMAT",
            "TIME_ZONE",
            "ACTIVE_FLAG",
        ],
        [
            [
                "SALES",
                "load_orders",
                "order_date",
                "BAD_DATE",
                "REJECT",
                "5%",
                "DD/MM/YYYY",
                "",
                "Y",
            ],
            ["SALES", "load_orders", "city", "TEXT_TOO_LONG", "TRIM", "10", "", "", "Y"],
        ],
    )
    config = load_config(root / "craft-connector.yml")
    with acting_as(ALICE):
        synced = sync_config(engine, config, read_config_files(root / "config"), apply=True)
    assert synced.applied, [f.message for f in synced.findings if f.status == "FAIL"]
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT COLUMN_NAME, PROBLEM, ACTION, ROW_LIMIT, DATE_FORMAT "
                "FROM CFG_LOAD_RULES ORDER BY COLUMN_NAME"
            )
        ).all()
        assert [(r[0], r[1], r[2], r[3], r[4]) for r in rows] == [
            ("city", "TEXT_TOO_LONG", "TRIM", "10", None),
            ("order_date", "BAD_DATE", "REJECT", "5%", "DD/MM/YYYY"),
        ]
        hist = conn.execute(text("SELECT COUNT(*) FROM AUD_CFG_LOAD_RULES_HISTORY")).scalar_one()
        assert hist == 2

    exported = tmp_path / "exported"
    export_config(engine, exported)
    exported_file = exported / "load_rules.csv"
    assert exported_file.exists()
    with exported_file.open(encoding="utf-8") as handle:
        exported_rows = list(csv.DictReader(handle))
    assert len(exported_rows) == 2
    assert exported_rows[0]["PROBLEM"] in {"BAD_DATE", "TEXT_TOO_LONG"}


@pytest.mark.parametrize(
    ("rule_row", "expected_parts"),
    [
        # Unknown column
        (
            ["SALES", "load_orders", "missing_col", "BAD_DATE", "REJECT", "5", "", "", "Y"],
            ("load_orders", "missing_col", "not in the target table", "columns.csv"),
        ),
        # Problem cannot occur on column type (BAD_DATE on VARCHAR)
        (
            ["SALES", "load_orders", "city", "BAD_DATE", "REJECT", "5", "", "", "Y"],
            ("load_orders", "city", "BAD_DATE", "cannot occur"),
        ),
        # Action not offered (TRIM on BAD_DATE)
        (
            ["SALES", "load_orders", "order_date", "BAD_DATE", "TRIM", "5", "", "", "Y"],
            ("load_orders", "TRIM", "BAD_DATE"),
        ),
        # SET_NULL on MERGE_KEY
        (
            ["SALES", "load_orders", "id", "BAD_NUMBER", "SET_NULL", "5", "", "", "Y"],
            ("load_orders", "id", "MERGE_KEY", "SET_NULL"),
        ),
        # SET_NULL on NOT NULL column
        (
            ["SALES", "load_orders", "order_date", "BAD_DATE", "SET_NULL", "5", "", "", "Y"],
            ("load_orders", "order_date", "NOT NULL", "SET_NULL"),
        ),
        # Missing ROW_LIMIT on REJECT
        (
            ["SALES", "load_orders", "city", "TEXT_TOO_LONG", "REJECT", "", "", "", "Y"],
            ("load_orders", "ROW_LIMIT"),
        ),
        # Unknown DATE_FORMAT element
        (
            [
                "SALES",
                "load_orders",
                "order_date",
                "BAD_DATE",
                "REJECT",
                "5",
                "DD/MM/ZZZZ",
                "",
                "Y",
            ],
            ("load_orders", "ZZZZ", "DATE_FORMAT"),
        ),
        # Unknown TIME_ZONE
        (
            [
                "SALES",
                "load_orders",
                "order_date",
                "BAD_DATE",
                "REJECT",
                "5",
                "DD/MM/YYYY",
                "Mars/Olympus",
                "Y",
            ],
            ("load_orders", "Mars/Olympus", "TIME_ZONE"),
        ),
        # Rule on non-managed-SQL-writer task (PYTHON)
        (
            ["SALES", "py_task", "", "BAD_DATE", "REJECT", "5", "", "", "Y"],
            ("py_task", "PYTHON"),
        ),
        # Rule on SETUP_TABLE
        (
            ["SALES", "setup_orders", "", "BAD_DATE", "REJECT", "5", "", "", "Y"],
            ("setup_orders", "SETUP_TABLE"),
        ),
    ],
)
def test_validate_refuses_invalid_load_rules_with_object_value_expected_remedy(
    engine_db, tmp_path, rule_row, expected_parts
):
    from etl_craft.config import load_config

    engine = engine_db.engine
    root = _make_project(tmp_path, engine_db, f"jdbc:duckdb:{tmp_path / 'wh.duckdb'}")
    _write_csv(
        root / "config" / "load_rules.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "COLUMN_NAME",
            "PROBLEM",
            "ACTION",
            "ROW_LIMIT",
            "DATE_FORMAT",
            "TIME_ZONE",
            "ACTIVE_FLAG",
        ],
        [rule_row],
    )
    config = load_config(root / "craft-connector.yml")
    # Invalid ACTION/ROW_LIMIT/DATE_FORMAT/TIME_ZONE may be caught at config sync OR validate.
    with acting_as(ALICE):
        try:
            synced = sync_config(engine, config, read_config_files(root / "config"), apply=True)
        except MetadataFileError as caught:
            message = str(caught)
            for part in expected_parts:
                assert part in message, f"expected {part!r} in {message!r}"
            return
    errors = [f.message for f in synced.findings if f.status == "FAIL"]
    joined = "\n".join(errors)
    assert errors, "expected validate_on to report a FAIL finding"
    for part in expected_parts:
        assert part in joined, f"expected {part!r} in {joined!r}"


def test_config_sync_refuses_reject_limit_with_exact_load_rules_csv_rows(engine_db, tmp_path):
    engine = engine_db.engine
    root = _make_project(tmp_path, engine_db, f"jdbc:duckdb:{tmp_path / 'wh.duckdb'}")
    with (root / "config" / "task_parameters.csv").open("a", encoding="utf-8") as handle:
        handle.write("SALES,load_orders,REJECT_LIMIT,50%,Y\n")
    config = load_config(root / "craft-connector.yml")
    with acting_as(ALICE), pytest.raises(MetadataFileError) as caught:
        sync_config(engine, config, read_config_files(root / "config"), apply=True)
    msg = str(caught.value)
    assert "REJECT_LIMIT" in msg
    assert "load_rules.csv" in msg
    assert "SALES,load_orders,,BAD_DATE,REJECT,50%,,,Y" in msg


def test_aud_load_rule_counts_status_explain_and_row_limit_override(
    engine_db, tmp_path, capsys, monkeypatch
):
    """Counts commit on SUCCESS/FAILED, show in status/explain, and ROW_LIMIT overrides."""
    engine = engine_db.engine
    monkeypatch.setenv("ETL_CRAFT_TOKEN", service_token(engine))
    wh = tmp_path / "wh.duckdb"
    root = _make_project(tmp_path, engine_db, f"jdbc:duckdb:{wh}")
    # Remove py_task so pipeline SALES runs setup_orders -> load_orders cleanly
    _write_csv(
        root / "config" / "tasks.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "TASK_TYPE",
            "HANDLER",
            "RUN_CONDITION",
            "TARGET_SCHEMA_NAME",
            "TARGET_TABLE_NAME",
            "ACTIVE_FLAG",
        ],
        [
            ["SALES", "setup_orders", "ETL", "SQL", "", "main", "orders", "Y"],
            [
                "SALES",
                "load_orders",
                "ETL",
                "SQL",
                "setup_orders.SUCCESS",
                "main",
                "orders",
                "Y",
            ],
        ],
    )
    _write_csv(
        root / "config" / "task_parameters.csv",
        ["PIPELINE_CODE", "TASK_CODE", "PARAMETER_NAME", "PARAMETER_VALUE", "ACTIVE_FLAG"],
        [
            ["SALES", "setup_orders", "SQL_ACTION", "SETUP_TABLE", "Y"],
            ["SALES", "setup_orders", "SETUP_FOR", "SCD1_MERGE", "Y"],
            ["SALES", "load_orders", "SQL_ACTION", "SCD1_MERGE", "Y"],
            ["SALES", "load_orders", "MERGE_KEY", "id", "Y"],
            ["SALES", "load_orders", "MERGE_COMPARE_COLUMNS", "order_date|city", "Y"],
            [
                "SALES",
                "load_orders",
                "SELECT_QUERY",
                (
                    "SELECT CAST(1 AS BIGINT) AS id, '05/06/2026' AS order_date, "
                    "'Bengaluru' AS city UNION ALL SELECT 2, '31/02/2026', 'Pune'"
                ),
                "Y",
            ],
        ],
    )
    _write_csv(
        root / "config" / "load_rules.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "COLUMN_NAME",
            "PROBLEM",
            "ACTION",
            "ROW_LIMIT",
            "DATE_FORMAT",
            "TIME_ZONE",
            "ACTIVE_FLAG",
        ],
        [
            [
                "SALES",
                "load_orders",
                "order_date",
                "BAD_DATE",
                "REJECT",
                "0",
                "DD/MM/YYYY",
                "",
                "Y",
            ],
            ["SALES", "load_orders", "city", "TEXT_TOO_LONG", "TRIM", "5", "", "", "Y"],
        ],
    )
    cfg = str(root / "craft-connector.yml")
    assert main(["--config", cfg, "deploy"]) == ExitCode.SUCCESS
    capsys.readouterr()
    # 1. --param TASK.REJECT_LIMIT is refused with load_rules.csv migration rows
    rc_bad = main(
        [
            "--config",
            cfg,
            "run",
            "--pipeline-code",
            "SALES",
            "--reason",
            "load rules test",
            "--request-key",
            "req-reject-limit",
            "--param",
            "load_orders.REJECT_LIMIT=50%",
        ]
    )
    assert rc_bad == ExitCode.USAGE
    err_out = capsys.readouterr().err
    assert "load_rules.csv" in err_out and "50%" in err_out

    # 2. First run fails because order_date BAD_DATE has 1 reject > ROW_LIMIT=0,
    #    AND AUD_LOAD_RULE_COUNTS still records the counts atomically on FAILED!
    rc_fail = main(
        ["--config", cfg, "run", "--pipeline-code", "SALES", "--reason", "load rules test"]
    )
    assert rc_fail != ExitCode.SUCCESS
    capsys.readouterr()

    with engine.connect() as conn:
        fail_counts = conn.execute(
            text(
                "SELECT COLUMN_NAME, PROBLEM, ACTION, ROW_COUNT "
                "FROM AUD_LOAD_RULE_COUNTS ORDER BY COLUMN_NAME, PROBLEM"
            )
        ).all()
    assert ("order_date", "BAD_DATE", "REJECT", 1) in [tuple(r) for r in fail_counts]

    # 3. Run with --param load_orders.ROW_LIMIT=50% succeeds and commits counts on SUCCESS!
    rc_ok = main(
        [
            "--config",
            cfg,
            "run",
            "--pipeline-code",
            "SALES",
            "--reason",
            "load rules test",
            "--request-key",
            "req-row-limit",
            "--param",
            "load_orders.ROW_LIMIT=50%",
        ]
    )
    assert rc_ok == ExitCode.SUCCESS
    capsys.readouterr()

    with engine.connect() as conn:
        run_id = conn.execute(
            text("SELECT MAX(PIPELINE_RUN_ID) FROM AUD_PIPELINES_RUN_LOG")
        ).scalar_one()

    # 4. status --output json and explain --output json expose load_rule_counts
    assert (
        main(
            [
                "--config",
                cfg,
                "status",
                "--pipeline-code",
                "SALES",
                "--run-id",
                str(run_id),
                "--format",
                "json",
            ]
        )
        == ExitCode.SUCCESS
    )
    status_payload = json.loads(capsys.readouterr().out)
    load_task = next(t for t in status_payload["tasks"] if t["task_code"] == "load_orders")
    lr_counts = load_task["explanation"]["task"]["load_rule_counts"]
    assert any(
        c["column_name"] == "city" and c["problem"] == "TEXT_TOO_LONG" and c["action"] == "TRIM"
        for c in lr_counts
    )
    assert any(
        c["column_name"] == "order_date" and c["problem"] == "BAD_DATE" and c["action"] == "REJECT"
        for c in lr_counts
    )

    # 5. explain text output shows load_rule lines
    assert (
        main(
            [
                "--config",
                cfg,
                "explain",
                "--pipeline-code",
                "SALES",
                "--task-code",
                "load_orders",
                "--run-id",
                str(run_id),
            ]
        )
        == ExitCode.SUCCESS
    )
    explain_text = capsys.readouterr().out
    assert "load_rule city TEXT_TOO_LONG TRIM: 1 rows" in explain_text
    assert "load_rule order_date BAD_DATE REJECT: 1 rows" in explain_text


def test_validate_refuses_named_column_on_composite_duplicate_key_and_allows_single_key(
    engine_db, tmp_path, capsys, monkeypatch
):
    """Validate refuses DUPLICATE_KEY naming one column of a composite MERGE_KEY."""
    monkeypatch.setenv("ETL_CRAFT_TOKEN", service_token(engine_db.engine))
    root = _make_project(
        tmp_path, engine_db, f"jdbc:duckdb:{(tmp_path / 'wh_comp.duckdb').as_posix()}"
    )
    _write_csv(
        root / "config" / "columns.csv",
        [
            "CATALOG_NAME",
            "SCHEMA_NAME",
            "TABLE_NAME",
            "COLUMN_NAME",
            "DATA_TYPE",
            "COLUMN_POSITION",
            "IS_NULLABLE",
            "ACTIVE_FLAG",
        ],
        [
            ["", "main", "orders", "id", "BIGINT", "1", "N", "Y"],
            ["", "main", "orders", "k2", "BIGINT", "2", "N", "Y"],
            ["", "main", "orders", "city", "VARCHAR(10)", "3", "Y", "Y"],
        ],
    )
    _write_csv(
        root / "config" / "task_parameters.csv",
        ["PIPELINE_CODE", "TASK_CODE", "PARAMETER_NAME", "PARAMETER_VALUE", "ACTIVE_FLAG"],
        [
            ["SALES", "setup_orders", "SQL_ACTION", "SETUP_TABLE", "Y"],
            ["SALES", "setup_orders", "SETUP_FOR", "SCD1_MERGE", "Y"],
            ["SALES", "load_orders", "SQL_ACTION", "SCD1_MERGE", "Y"],
            ["SALES", "load_orders", "MERGE_KEY", "id|k2", "Y"],
            ["SALES", "load_orders", "MERGE_COMPARE_COLUMNS", "city", "Y"],
            [
                "SALES",
                "load_orders",
                "SELECT_QUERY",
                "SELECT CAST(1 AS BIGINT) AS id, CAST(2 AS BIGINT) AS k2, 'Pune' AS city",
                "Y",
            ],
            ["SALES", "py_task", "SCRIPT_FILE", "python_scripts/noop.py", "Y"],
            ["SALES", "py_task", "SCRIPT_KIND", "UTILITY", "Y"],
        ],
    )
    cfg_path = str(root / "craft-connector.yml")
    for named in ("id", "k2"):
        _write_csv(
            root / "config" / "load_rules.csv",
            [
                "PIPELINE_CODE",
                "TASK_CODE",
                "COLUMN_NAME",
                "PROBLEM",
                "ACTION",
                "ROW_LIMIT",
                "DATE_FORMAT",
                "TIME_ZONE",
                "ACTIVE_FLAG",
            ],
            [["SALES", "load_orders", named, "DUPLICATE_KEY", "REJECT", "5", "", "", "Y"]],
        )
        rc = main(["--config", cfg_path, "deploy", "--plan"])
        out = capsys.readouterr()
        combined = out.out + out.err
        assert rc == ExitCode.FAILURE, (
            f"expected validate refusal for {named}, got {rc}: {combined}"
        )
        assert "COLUMN_NAME" in combined and "empty" in combined.lower()

    # Empty COLUMN_NAME passes on composite key
    _write_csv(
        root / "config" / "load_rules.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "COLUMN_NAME",
            "PROBLEM",
            "ACTION",
            "ROW_LIMIT",
            "DATE_FORMAT",
            "TIME_ZONE",
            "ACTIVE_FLAG",
        ],
        [["SALES", "load_orders", "", "DUPLICATE_KEY", "REJECT", "5", "", "", "Y"]],
    )
    rc_ok = main(["--config", cfg_path, "deploy", "--plan"])
    out_ok = capsys.readouterr()
    assert rc_ok == ExitCode.SUCCESS, out_ok.out + out_ok.err


@pytest.mark.parametrize("action,is_merge", [("APPEND_TABLE", False), ("SCD1_MERGE", True)])
def test_reject_limit_db_refusal_and_printed_rows_pass_validate_for_append_and_merge(
    engine_db, tmp_path, capsys, monkeypatch, action, is_merge
):
    """input_refusal names load_rules.csv + validate; validate prints once; rows pass validate."""
    from etl_craft.core.compatibility import input_refusal
    from etl_craft.core.enums import Handler, InputKind
    from etl_craft.core.errors import MetadataError
    from etl_craft.handlers.parameters import require_task_parameters

    engine = engine_db.engine
    monkeypatch.setenv("ETL_CRAFT_TOKEN", service_token(engine))

    # 1. input_refusal and require_task_parameters name load_rules.csv and validate
    refusal = input_refusal(InputKind.PARAMETER, "REJECT_LIMIT")
    assert "config/load_rules.csv" in refusal
    assert "etl-craft validate" in refusal
    assert "upgrade the component" not in refusal
    with pytest.raises(MetadataError, match=r"config/load_rules\.csv.*etl-craft validate"):
        require_task_parameters(Handler.SQL, {"REJECT_LIMIT": "50%", "SQL_ACTION": "APPEND_TABLE"})

    # 2. Check APPEND_TABLE and SCD1_MERGE: validate prints once and printed rows pass validate
    sub = tmp_path / f"p_{action.lower()}"
    root = _make_project(sub, engine_db, f"jdbc:duckdb:{(sub / 'wh.duckdb').as_posix()}")
    _write_csv(
        root / "config" / "columns.csv",
        [
            "CATALOG_NAME",
            "SCHEMA_NAME",
            "TABLE_NAME",
            "COLUMN_NAME",
            "DATA_TYPE",
            "COLUMN_POSITION",
            "IS_NULLABLE",
            "ACTIVE_FLAG",
        ],
        [
            ["", "main", "orders", "id", "BIGINT", "1", "N", "Y"],
            ["", "main", "orders", "order_date", "DATE", "2", "Y", "Y"],
            ["", "main", "orders", "city", "VARCHAR(10)", "3", "Y", "Y"],
        ],
    )
    task_params = [
        ["SALES", "setup_orders", "SQL_ACTION", "SETUP_TABLE", "Y"],
        ["SALES", "setup_orders", "SETUP_FOR", action, "Y"],
        ["SALES", "load_orders", "SQL_ACTION", action, "Y"],
        [
            "SALES",
            "load_orders",
            "SELECT_QUERY",
            "SELECT CAST(1 AS BIGINT) AS id, '2026-06-05' AS order_date, 'Pune' AS city",
            "Y",
        ],
        ["SALES", "py_task", "SCRIPT_FILE", "python_scripts/noop.py", "Y"],
        ["SALES", "py_task", "SCRIPT_KIND", "UTILITY", "Y"],
    ]
    if is_merge:
        task_params.extend(
            [
                ["SALES", "load_orders", "MERGE_KEY", "id", "Y"],
                ["SALES", "load_orders", "MERGE_COMPARE_COLUMNS", "order_date|city", "Y"],
            ]
        )
    _write_csv(
        root / "config" / "task_parameters.csv",
        ["PIPELINE_CODE", "TASK_CODE", "PARAMETER_NAME", "PARAMETER_VALUE", "ACTIVE_FLAG"],
        task_params,
    )
    cfg_path = str(root / "craft-connector.yml")
    assert main(["--config", cfg_path, "deploy"]) == ExitCode.SUCCESS
    capsys.readouterr()

    # Leave a REJECT_LIMIT row directly in CFG_TASK_PARAMETERS in the Engine DB
    with acting_as(ALICE), engine.begin() as conn:
        tid = conn.execute(
            text(
                "SELECT t.TASK_ID FROM CFG_TASKS t JOIN CFG_PIPELINES p "
                "ON p.PIPELINE_ID=t.PIPELINE_ID "
                "WHERE p.PIPELINE_CODE='SALES' AND t.TASK_CODE='load_orders'"
            )
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO CFG_TASK_PARAMETERS "
                "(TASK_ID, PARAMETER_NAME, PARAMETER_VALUE, ACTIVE_FLAG) "
                "VALUES (:t, 'REJECT_LIMIT', '10%', 'Y')"
            ),
            {"t": tid},
        )

    assert main(["--config", cfg_path, "validate", "--format", "json"]) == ExitCode.FAILURE
    v_payload = json.loads(capsys.readouterr().out)
    findings = [
        f["message"]
        for f in v_payload["findings"]
        if f["status"] == "FAIL" and "REJECT_LIMIT" in f["message"]
    ]
    assert len(findings) == 1, f"expected 1 REJECT_LIMIT message, got {len(findings)}: {findings}"
    msg = findings[0]
    assert ("NULL_KEY" in msg) is is_merge
    assert ("DUPLICATE_KEY" in msg) is is_merge

    # Extract printed CSV rows, remove REJECT_LIMIT, write load_rules.csv, deploy and validate
    suggested = [
        line.strip().split(",")
        for line in msg.splitlines()
        if line.strip().startswith("SALES,load_orders,")
    ]
    assert suggested, f"no suggested CSV rows found in: {msg}"
    with acting_as(ALICE), engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM CFG_TASK_PARAMETERS WHERE TASK_ID=:t AND PARAMETER_NAME='REJECT_LIMIT'"
            ),
            {"t": tid},
        )
    _write_csv(
        root / "config" / "load_rules.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "COLUMN_NAME",
            "PROBLEM",
            "ACTION",
            "ROW_LIMIT",
            "DATE_FORMAT",
            "TIME_ZONE",
            "ACTIVE_FLAG",
        ],
        suggested,
    )
    rc_deploy = main(["--config", cfg_path, "deploy"])
    deploy_out = capsys.readouterr()
    assert rc_deploy == ExitCode.SUCCESS, deploy_out.out + deploy_out.err
    rc_val = main(["--config", cfg_path, "validate"])
    val_out = capsys.readouterr()
    assert rc_val == ExitCode.SUCCESS, val_out.out + val_out.err


def test_validate_accepts_python_landing_rules_refuses_keys_and_no_target(
    engine_db, tmp_path, capsys, monkeypatch
):
    """A.2: validate accepts Python landing rules and refuses NULL_KEY/DUPLICATE_KEY/no target."""
    engine = engine_db.engine
    monkeypatch.setenv("ETL_CRAFT_TOKEN", service_token(engine))
    root = _make_project(tmp_path, engine_db, f"jdbc:duckdb:{(tmp_path / 'wh.duckdb').as_posix()}")
    _write_csv(
        root / "config" / "tasks.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "TASK_TYPE",
            "HANDLER",
            "RUN_CONDITION",
            "TARGET_SCHEMA_NAME",
            "TARGET_TABLE_NAME",
            "ACTIVE_FLAG",
        ],
        [
            ["SALES", "setup_orders", "ETL", "SQL", "", "main", "orders", "Y"],
            ["SALES", "land_orders", "ETL", "PYTHON", "", "main", "orders", "Y"],
            ["SALES", "py_no_target", "ETL", "PYTHON", "", "", "", "Y"],
        ],
    )
    _write_csv(
        root / "config" / "task_parameters.csv",
        ["PIPELINE_CODE", "TASK_CODE", "PARAMETER_NAME", "PARAMETER_VALUE", "ACTIVE_FLAG"],
        [
            ["SALES", "setup_orders", "SQL_ACTION", "SETUP_TABLE", "Y"],
            ["SALES", "setup_orders", "SETUP_FOR", "APPEND_TABLE", "Y"],
            ["SALES", "land_orders", "SCRIPT_FILE", "python_scripts/noop.py", "Y"],
            ["SALES", "land_orders", "SCRIPT_KIND", "INGESTION", "Y"],
            ["SALES", "py_no_target", "SCRIPT_FILE", "python_scripts/noop.py", "Y"],
            ["SALES", "py_no_target", "SCRIPT_KIND", "UTILITY", "Y"],
        ],
    )
    # 1. Valid rule on Python landing task passes deploy + validate
    _write_csv(
        root / "config" / "load_rules.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "COLUMN_NAME",
            "PROBLEM",
            "ACTION",
            "ROW_LIMIT",
            "DATE_FORMAT",
            "TIME_ZONE",
            "ACTIVE_FLAG",
        ],
        [["SALES", "land_orders", "city", "TEXT_TOO_LONG", "REJECT", "10", "", "", "Y"]],
    )
    cfg = str(root / "craft-connector.yml")
    assert main(["--config", cfg, "deploy"]) == ExitCode.SUCCESS
    capsys.readouterr()
    assert main(["--config", cfg, "validate"]) == ExitCode.SUCCESS
    capsys.readouterr()

    # 2. NULL_KEY and DUPLICATE_KEY on Python landing task are refused
    for bad_problem in ("NULL_KEY", "DUPLICATE_KEY"):
        _write_csv(
            root / "config" / "load_rules.csv",
            [
                "PIPELINE_CODE",
                "TASK_CODE",
                "COLUMN_NAME",
                "PROBLEM",
                "ACTION",
                "ROW_LIMIT",
                "DATE_FORMAT",
                "TIME_ZONE",
                "ACTIVE_FLAG",
            ],
            [["SALES", "land_orders", "", bad_problem, "REJECT", "10", "", "", "Y"]],
        )
        assert main(["--config", cfg, "deploy", "--plan"]) == ExitCode.FAILURE
        out = capsys.readouterr()
        assert bad_problem in (out.out + out.err)

    # 3. Rule on Python task without a declared landing target is refused
    _write_csv(
        root / "config" / "load_rules.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "COLUMN_NAME",
            "PROBLEM",
            "ACTION",
            "ROW_LIMIT",
            "DATE_FORMAT",
            "TIME_ZONE",
            "ACTIVE_FLAG",
        ],
        [["SALES", "py_no_target", "", "BAD_DATE", "REJECT", "5", "", "", "Y"]],
    )
    assert main(["--config", cfg, "deploy", "--plan"]) == ExitCode.FAILURE
    out = capsys.readouterr()
    assert "py_no_target" in (out.out + out.err) and "landing target" in (out.out + out.err)


def test_python_landing_row_limit_override_and_counts_in_alerts(
    engine_db, tmp_path, capsys, monkeypatch
):
    """A.7 + C.2: --param TASK.ROW_LIMIT works on Python landing; $$load_rule_counts in alerts."""
    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.core.load_rules import LoadRuleCount
    from etl_craft.engine.repository.load_rules import (
        fetch_pipeline_run_load_rule_counts,
    )
    from etl_craft.handlers.alert_message import format_load_rule_counts

    engine = engine_db.engine
    monkeypatch.setenv("ETL_CRAFT_TOKEN", service_token(engine))
    wh = tmp_path / "wh.duckdb"
    root = _make_project(tmp_path, engine_db, f"jdbc:duckdb:{wh}")
    (root / "python_scripts" / "land.py").write_text(
        """from etl_craft.scripting import ScriptResult

def run(task):
    rows = [
        {"id": 1, "order_date": "2026-06-05", "city": "Pune"},
        {"id": 2, "order_date": "2026-06-05", "city": "Bengaluru_VeryLong"},
        {"id": 3, "order_date": "2026-06-05", "city": "Hyderabad_VeryLong"},
    ]
    return ScriptResult(task.replace_landing(iter(rows)))
""",
        encoding="utf-8",
    )
    _write_csv(
        root / "config" / "tasks.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "TASK_TYPE",
            "HANDLER",
            "RUN_CONDITION",
            "TARGET_SCHEMA_NAME",
            "TARGET_TABLE_NAME",
            "ACTIVE_FLAG",
        ],
        [
            ["SALES", "setup_orders", "ETL", "SQL", "", "main", "orders", "Y"],
            [
                "SALES",
                "land_orders",
                "ETL",
                "PYTHON",
                "setup_orders.SUCCESS",
                "main",
                "orders",
                "Y",
            ],
        ],
    )
    _write_csv(
        root / "config" / "task_parameters.csv",
        ["PIPELINE_CODE", "TASK_CODE", "PARAMETER_NAME", "PARAMETER_VALUE", "ACTIVE_FLAG"],
        [
            ["SALES", "setup_orders", "SQL_ACTION", "SETUP_TABLE", "Y"],
            ["SALES", "setup_orders", "SETUP_FOR", "APPEND_TABLE", "Y"],
            ["SALES", "land_orders", "SCRIPT_FILE", "python_scripts/land.py", "Y"],
            ["SALES", "land_orders", "SCRIPT_KIND", "INGESTION", "Y"],
        ],
    )
    _write_csv(
        root / "config" / "load_rules.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "COLUMN_NAME",
            "PROBLEM",
            "ACTION",
            "ROW_LIMIT",
            "DATE_FORMAT",
            "TIME_ZONE",
            "ACTIVE_FLAG",
        ],
        [["SALES", "land_orders", "city", "TEXT_TOO_LONG", "REJECT", "1", "", "", "Y"]],
    )
    cfg = str(root / "craft-connector.yml")
    assert main(["--config", cfg, "deploy"]) == ExitCode.SUCCESS
    capsys.readouterr()

    # Over default ROW_LIMIT=1 -> fails; with --param land_orders.ROW_LIMIT=5 -> succeeds
    rc_over = main(["--config", cfg, "run", "--pipeline-code", "SALES", "--reason", "over"])
    capsys.readouterr()
    assert rc_over != ExitCode.SUCCESS

    rc_ok = main(
        [
            "--config",
            cfg,
            "run",
            "--pipeline-code",
            "SALES",
            "--param",
            "land_orders.ROW_LIMIT=5",
            "--request-key",
            "land-override-1",
            "--reason",
            "override",
        ]
    )
    out_ok = capsys.readouterr()
    assert rc_ok == ExitCode.SUCCESS, out_ok.out + out_ok.err

    with engine.connect() as conn:
        run_id = conn.execute(
            text("SELECT MAX(PIPELINE_RUN_ID) FROM AUD_PIPELINES_RUN_LOG")
        ).scalar_one()
        fetched = fetch_pipeline_run_load_rule_counts(conn, int(run_id))
    assert fetched == (
        ("land_orders", LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 2)),
    )
    formatted = format_load_rule_counts(fetched)
    assert formatted == "land_orders: city TEXT_TOO_LONG REJECT (2)"


def test_validate_accepts_empty_text_on_binary_and_complex_columns(engine_db, tmp_path):
    """validate accepts EMPTY_TEXT=SET_NULL on BYTEA/BLOB and ARRAY/STRUCT columns."""
    engine = engine_db.engine
    root = _make_project(tmp_path, engine_db, f"jdbc:duckdb:{tmp_path / 'wh.duckdb'}")
    with (root / "config" / "columns.csv").open("a", encoding="utf-8") as handle:
        handle.write("main,orders,payload,BLOB,5,Y,\n")
        handle.write("main,orders,tags,VARCHAR[],6,Y,\n")
    _write_csv(
        root / "config" / "load_rules.csv",
        [
            "PIPELINE_CODE",
            "TASK_CODE",
            "COLUMN_NAME",
            "PROBLEM",
            "ACTION",
            "ROW_LIMIT",
            "DATE_FORMAT",
            "TIME_ZONE",
            "ACTIVE_FLAG",
        ],
        [
            ["SALES", "load_orders", "payload", "EMPTY_TEXT", "SET_NULL", "5", "", "", "Y"],
            ["SALES", "load_orders", "tags", "EMPTY_TEXT", "SET_NULL", "5", "", "", "Y"],
        ],
    )
    config = load_config(root / "craft-connector.yml")
    with acting_as(ALICE):
        synced = sync_config(engine, config, read_config_files(root / "config"), apply=True)
    fails = [f.message for f in synced.findings if f.status == "FAIL" and "EMPTY_TEXT" in f.message]
    assert fails == [], fails
