"""Unit tests for load-rule enums, date formats, type classification and ROW_LIMIT overrides."""

from __future__ import annotations

import json

import pytest

from etl_craft.core.date_formats import parse_date_format, validate_time_zone
from etl_craft.core.definitions import Definition
from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import MetadataError
from etl_craft.core.load_rules import (
    ColumnKind,
    LoadRule,
    RowLimit,
    applicable_problems,
    classify_type,
    parse_row_limit,
    reject_limit_migration_message,
    resolve_rule,
    validate_rule_action,
)
from etl_craft.engine.run_overrides import effective

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("raw", "kind", "length", "precision", "scale"),
    [
        ("VARCHAR(40)", ColumnKind.TEXT, 40, None, None),
        ("CHARACTER VARYING(12)", ColumnKind.TEXT, 12, None, None),
        ("TEXT", ColumnKind.TEXT, None, None, None),
        ("BIGINT", ColumnKind.INTEGER, None, None, None),
        ("INTEGER", ColumnKind.INTEGER, None, None, None),
        ("NUMBER(38, 0)", ColumnKind.DECIMAL, None, 38, 0),
        ("DECIMAL(10, 2)", ColumnKind.DECIMAL, None, 10, 2),
        ("NUMERIC(18,4)", ColumnKind.DECIMAL, None, 18, 4),
        ("DOUBLE PRECISION", ColumnKind.FLOAT, None, None, None),
        ("DATE", ColumnKind.DATE, None, None, None),
        ("TIMESTAMP WITH TIME ZONE", ColumnKind.TIMESTAMP, None, None, None),
        ("BOOLEAN", ColumnKind.BOOLEAN, None, None, None),
    ],
)
def test_classify_type_parses_kind_and_facets(raw, kind, length, precision, scale):
    info = classify_type(raw)
    assert info.kind == kind
    assert info.max_length == length
    assert info.precision == precision
    assert info.scale == scale


def test_applicable_problems_matches_column_kind():
    assert LoadProblem.TEXT_TOO_LONG in applicable_problems(
        classify_type("VARCHAR(10)"), named_column=True
    )
    assert LoadProblem.EMPTY_TEXT in applicable_problems(
        classify_type("VARCHAR(10)"), named_column=True
    )
    assert LoadProblem.BAD_DATE not in applicable_problems(
        classify_type("VARCHAR(10)"), named_column=True
    )
    assert LoadProblem.TEXT_TOO_LONG not in applicable_problems(
        classify_type("TEXT"), named_column=True
    )
    assert LoadProblem.BAD_DATE in applicable_problems(classify_type("DATE"), named_column=True)
    assert LoadProblem.BAD_NUMBER in applicable_problems(classify_type("BIGINT"), named_column=True)
    assert LoadProblem.BAD_VALUE in applicable_problems(classify_type("BOOLEAN"), named_column=True)


def test_resolve_rule_named_column_beats_wildcard_and_defaults():
    rules = (
        LoadRule(None, LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, RowLimit(10, False)),
        LoadRule("city", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, RowLimit(5, False)),
    )
    assert resolve_rule(rules, "CITY", LoadProblem.TEXT_TOO_LONG).action == LoadAction.TRIM
    assert resolve_rule(rules, "notes", LoadProblem.TEXT_TOO_LONG).action == LoadAction.REJECT
    assert resolve_rule(rules, "order_date", LoadProblem.BAD_DATE).action == LoadAction.FAIL


def test_validate_rule_action_refuses_unoffered_action_and_missing_limit():
    with pytest.raises(MetadataError, match="ACTION='TRIM' is not allowed for PROBLEM=BAD_DATE"):
        validate_rule_action(LoadProblem.BAD_DATE, LoadAction.TRIM, "P.T")
    validate_rule_action(LoadProblem.TEXT_TOO_LONG, LoadAction.FAIL, "P.T")
    validate_rule_action(LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, "P.T")


def test_parse_date_format_valid_epoch_and_unknown_elements():
    parsed = parse_date_format("DD/MM/YYYY HH24:MI:SS", "P.T")
    assert parsed.epoch is None
    assert parsed.has_time
    assert parsed.translate("postgres") == "DD/MM/YYYY HH24:MI:SS"
    assert parsed.translate("duckdb") == "%d/%m/%Y %H:%M:%S"
    assert parsed.translate("trino") == "%d/%m/%Y %H:%i:%s"
    assert parsed.translate("snowflake") == "DD/MM/YYYY HH24:MI:SS"
    assert parsed.translate("databricks") == "dd/MM/yyyy HH:mm:ss"

    epoch = parse_date_format("EPOCH_SECONDS", "P.T")
    assert epoch.epoch == "EPOCH_SECONDS"

    with pytest.raises(MetadataError, match=r"unknown format element.*ZZZZ"):
        parse_date_format("DD/MM/ZZZZ", "P.T")


def test_validate_time_zone_accepts_iana_and_refuses_unknown():
    assert validate_time_zone("Asia/Kolkata", "P.T") == "Asia/Kolkata"
    assert validate_time_zone("UTC", "P.T") == "UTC"
    with pytest.raises(MetadataError, match="TIME_ZONE='Mars/Olympus'"):
        validate_time_zone("Mars/Olympus", "P.T")


def test_reject_limit_migration_message_lists_exact_load_rules_csv_rows():
    message = reject_limit_migration_message("ALPHA", "load_orders", "50%")
    assert "load_rules.csv" in message
    assert "ALPHA,load_orders,,BAD_DATE,REJECT,50%,,,Y" in message
    assert "ALPHA,load_orders,,DUPLICATE_KEY,REJECT,50%,,,Y" in message


def test_effective_definition_overrides_active_limited_load_rules_only():
    original = Definition.read(
        json.dumps(
            {
                "_version": 2,
                "CFG_TASKS": {
                    "columns": ["task_id", "task_code", "pipeline_id"],
                    "rows": [{"task_id": 1, "task_code": "load", "pipeline_id": 1}],
                },
                "CFG_TASK_PARAMETERS": {
                    "columns": ["task_id", "parameter_name", "parameter_value"],
                    "rows": [],
                },
                "CFG_LOAD_RULES": {
                    "columns": [
                        "task_id",
                        "column_name",
                        "problem",
                        "action",
                        "row_limit",
                        "active_flag",
                    ],
                    "rows": [
                        {
                            "task_id": 1,
                            "column_name": None,
                            "problem": "BAD_DATE",
                            "action": "REJECT",
                            "row_limit": "5",
                            "active_flag": "Y",
                        },
                        {
                            "task_id": 1,
                            "column_name": "city",
                            "problem": "TEXT_TOO_LONG",
                            "action": "TRIM",
                            "row_limit": "10",
                            "active_flag": "Y",
                        },
                        {
                            "task_id": 1,
                            "column_name": None,
                            "problem": "BAD_NUMBER",
                            "action": "FAIL",
                            "row_limit": None,
                            "active_flag": "Y",
                        },
                    ],
                },
            }
        )
    )
    overlaid = effective(original, {"load": {"ROW_LIMIT": "25%"}}, 1)
    rows = overlaid.rows["CFG_LOAD_RULES"]
    assert rows[0]["row_limit"] == "25%"
    assert rows[1]["row_limit"] == "25%"
    assert rows[2]["row_limit"] is None
    assert original.rows["CFG_LOAD_RULES"][0]["row_limit"] == "5"


def test_parse_row_limit_bounds():
    assert parse_row_limit("0%", "P.T").rows(100) == 0
    assert parse_row_limit("50%", "P.T").rows(7) == 3
    assert parse_row_limit("100%", "P.T").rows(7) == 7
    assert parse_row_limit("12", "P.T").rows(7) == 12


@pytest.mark.parametrize("fail_at", ["rollback", "restage"])
def test_diagnose_write_failure_preserves_original_error_when_warehouse_is_gone(fail_at):
    """If rollback or restage fails during diagnosis, the original HandlerError is re-raised."""
    from types import SimpleNamespace

    from sqlalchemy.exc import OperationalError

    from etl_craft.core.enums import SqlAction
    from etl_craft.core.errors import HandlerError
    from etl_craft.handlers.sql.rejects import diagnose_write_failure
    from etl_craft.handlers.sql.spec import SqlTask

    original = HandlerError("connection dropped while writing target")

    class _Conn:
        def rollback(self):
            if fail_at == "rollback":
                raise OperationalError("ROLLBACK", {}, Exception("warehouse went away"))

    session = SimpleNamespace(
        dialect=SimpleNamespace(replace_strategy="transactional"),
        conn=_Conn(),
    )
    task = SqlTask(SqlAction.SCD1_MERGE, "s.t", "SELECT 1 AS id", "inline")

    def _restage():
        raise HandlerError("warehouse went away during restage")

    with pytest.raises(HandlerError) as caught:
        diagnose_write_failure(session, task, original, restage=_restage)
    assert caught.value is original


def test_postgres_pre_16_uses_temp_function_and_16_uses_builtin():
    """PostgreSQL 14 uses pg_temp.etl_input_is_valid; 16 uses pg_input_is_valid."""
    from types import SimpleNamespace

    from etl_craft.core.errors import SqlGuardError
    from etl_craft.dialects.warehouse.load_rules import ColumnPlanOptions, build_column_plan
    from etl_craft.dialects.warehouse.registry import for_key

    pg = for_key("postgres")
    assert "16 and later" not in pg.safe_cast

    conn_14 = SimpleNamespace(dialect=SimpleNamespace(server_version_info=(14, 11)))
    conn_16 = SimpleNamespace(dialect=SimpleNamespace(server_version_info=(16, 4)))

    plan_14 = build_column_plan(
        pg,
        "s.d",
        "DATE",
        "TEXT",
        ColumnPlanOptions(date_format="DD/MM/YYYY"),
        conn=conn_14,
    )
    plan_16 = build_column_plan(
        pg,
        "s.d",
        "DATE",
        "TEXT",
        ColumnPlanOptions(date_format="DD/MM/YYYY"),
        conn=conn_16,
    )
    assert "pg_temp.etl_input_is_valid(" in plan_14.valid_expr
    assert "pg_input_is_valid(" not in plan_14.valid_expr
    assert "pg_input_is_valid(" in plan_16.valid_expr
    assert "pg_temp.etl_input_is_valid(" not in plan_16.valid_expr

    # Text length never uses pg_temp.etl_input_is_valid (explicit CAST to VARCHAR(n) truncates)
    text_plan_14 = build_column_plan(pg, "s.code", "VARCHAR(5)", "TEXT", conn=conn_14)
    assert "etl_input_is_valid" not in str(text_plan_14.problem_conditions)
    assert "etl_input_is_valid" not in text_plan_14.valid_expr

    # Unvalidated raw SQL text as target type is refused before dynamic SQL generation
    with pytest.raises(SqlGuardError):
        build_column_plan(pg, "s.x", "INT); DROP TABLE t; --", "TEXT", conn=conn_14)

    # prepare_screening creates the function only when needed and names TEMPORARY GRANT on 42501
    executed: list[str] = []

    class _RecordingConn:
        engine = SimpleNamespace(url=SimpleNamespace(database="warehouse_db", username="loader"))

        def execute(self, stmt):
            executed.append(str(stmt))

    rec = _RecordingConn()
    pg.prepare_screening(rec, "SELECT CHAR_LENGTH(s.code) > 5 FROM stage s")
    assert executed == []
    pg.prepare_screening(rec, f"SELECT {plan_14.valid_expr} FROM stage s")
    assert len(executed) == 1
    assert "CREATE OR REPLACE FUNCTION pg_temp.etl_input_is_valid" in executed[0]

    from sqlalchemy.exc import ProgrammingError

    class _DeniedError(Exception):
        sqlstate = "42501"

    class _DeniedConn:
        engine = SimpleNamespace(url=SimpleNamespace(database="warehouse_db", username="loader"))

        def execute(self, stmt):
            raise ProgrammingError(str(stmt), {}, _DeniedError("permission denied"))

    with pytest.raises(
        SqlGuardError,
        match=r"TEMPORARY.*GRANT TEMPORARY ON DATABASE",
    ):
        pg.prepare_screening(_DeniedConn(), f"SELECT {plan_14.valid_expr} FROM stage s")


def test_databricks_finite_float_cond_avoids_isinf():
    """Databricks SQL has no isinf(); finite_float_cond uses ABS(col) < Infinity."""
    from etl_craft.dialects.warehouse.databricks import DatabricksWarehouse
    from etl_craft.dialects.warehouse.load_rules import finite_float_cond

    expr = finite_float_cond(DatabricksWarehouse(), "s.x")
    assert "isinf" not in expr.lower(), expr
    assert expr == "(ABS(s.x) < CAST('Infinity' AS DOUBLE))", expr


def test_applicable_problems_includes_empty_text_for_binary_and_complex():
    """BINARY and COMPLEX columns accept EMPTY_TEXT rules (matching build_column_plan)."""
    from etl_craft.core.load_rules import applicable_problems, classify_type

    for sql_type in ("BYTEA", "BLOB", "INTEGER[]", "STRUCT(a INT)"):
        probs = applicable_problems(classify_type(sql_type), named_column=True)
        assert LoadProblem.EMPTY_TEXT in probs, (sql_type, probs)
