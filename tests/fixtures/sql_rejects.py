"""Load-rule reject assertions shared by the local and cloud warehouse suites."""

from datetime import date

import pytest

from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import HandlerError
from etl_craft.core.load_rules import LoadRule, RowLimit, parse_row_limit


def reject_all_rules(limit: str) -> tuple[LoadRule, ...]:
    """Return REJECT rules with ``limit`` for every rejectable problem."""
    parsed: RowLimit = parse_row_limit(limit, "test")
    return tuple(
        LoadRule(None, problem, LoadAction.REJECT, parsed)
        for problem in (
            LoadProblem.TEXT_TOO_LONG,
            LoadProblem.BAD_DATE,
            LoadProblem.BAD_NUMBER,
            LoadProblem.BAD_VALUE,
            LoadProblem.EMPTY_TEXT,
            LoadProblem.NULL_VALUE,
            LoadProblem.NULL_KEY,
            LoadProblem.DUPLICATE_KEY,
        )
    )


SHAPE = "SELECT CAST(1 AS BIGINT) AS id, CAST(NULL AS DATE) AS order_date, 'Pune' AS city"
"""A target's shape: a key, a date and a text column."""

MESSY = (
    "SELECT CAST(1 AS BIGINT) AS id, '2026-01-31' AS order_date, 'Pune' AS city "
    "UNION ALL SELECT 2, '2026-02-30', 'Delhi' "
    "UNION ALL SELECT NULL, '2026-01-01', 'Agra' "
    "UNION ALL SELECT 3, '2026-01-02', 'Goa' "
    "UNION ALL SELECT 3, '2026-01-03', 'Goa' "
    "UNION ALL SELECT 4, '2026-01-04', 'Leh'"
)
"""Two good rows, a bad date, a NULL key and a key returned twice."""

MERGE = {"MERGE_KEY": "id", "MERGE_COMPARE_COLUMNS": "order_date|city"}


def set_aside(w, target):
    """Return ``<target>__rejects`` as (id, order_date, column, reason, task run), lower case."""
    rows = w.rows(
        "SELECT id, order_date, EC_REJECT_COLUMN, EC_REJECT_REASON, EC_TASK_RUN_ID "
        f"FROM {w.name(target + '__rejects')}"
    )
    return sorted(
        ((row[0], row[1], row[2].lower(), row[3].lower(), row[4]) for row in rows), key=str
    )


def loaded(w, target):
    """Return the target's rows as (id, order_date, city)."""
    return sorted(w.rows(f"SELECT id, order_date, city FROM {w.name(target)}"), key=str)


REJECTS_COLUMNS = [
    "id",
    "order_date",
    "city",
    "ec_pipeline_run_id",
    "ec_pipeline_id",
    "ec_task_run_id",
    "ec_created_at",
    "ec_created_by",
    "ec_reject_reason",
    "ec_reject_column",
]


def check_rejects(w, target, merge="SCD1_MERGE"):
    """The rows that do not fit always wait aside; the good ones load only within the limit."""
    params = {**MERGE, "SQL_ACTION": merge, "TARGET_OBJECT": target}
    w.setup(target, SHAPE, merge)
    with pytest.raises(
        HandlerError,
        match=r"more than ROW_LIMIT=1 allows \(1\)\), so the target was not written",
    ):
        w.run("load", **params, SELECT_QUERY=MESSY, load_rules=reject_all_rules("1"))
    assert loaded(w, target) == []
    run = w.task("load").task_run_id
    messy = [
        ("2", "2026-02-30", "order_date", "bad_date: expected iso 8601 date (yyyy-mm-dd)", run),
        ("3", "2026-01-02", "id", "duplicate_key: merge_key returned more than once", run),
        ("3", "2026-01-03", "id", "duplicate_key: merge_key returned more than once", run),
        (None, "2026-01-01", "id", "null_key: null in merge_key", run),
    ]
    assert set_aside(w, target) == messy
    assert w.columns(target + "__rejects") == REJECTS_COLUMNS

    result = w.run("load", **params, SELECT_QUERY=MESSY, load_rules=reject_all_rules("67%"))
    assert (result.source_count, result.insert_count, result.reject_count) == (6, 2, 4)
    assert loaded(w, target) == [(1, date(2026, 1, 31), "Pune"), (4, date(2026, 1, 4), "Leh")]
    assert set_aside(w, target) == messy
    stamped = w.rows(
        "SELECT DISTINCT ec_pipeline_run_id, ec_pipeline_id, ec_created_at IS NOT NULL "
        f"FROM {w.name(target + '__rejects')}"
    )
    assert stamped == [(w.pipeline_run_id, w.pipeline_id, True)]

    retry = "SELECT CAST(2 AS BIGINT) AS id, '2026-02-30' AS order_date, 'Delhi' AS city"
    assert (
        w.run("load", **params, SELECT_QUERY=retry, load_rules=reject_all_rules("1")).reject_count
        == 1
    )
    assert set_aside(w, target) == [
        ("2", "2026-02-30", "order_date", "bad_date: expected iso 8601 date (yyyy-mm-dd)", run)
    ]


def check_dedupe_counts(w, target, kind):
    """Count only excess rows among accepted rows in each source batch."""
    w.setup(target, SHAPE, kind)
    params = {
        **MERGE,
        "TARGET_OBJECT": target,
        "SQL_ACTION": kind,
        "MERGE_DEDUPE_ORDER": "order_date DESC",
    }
    rules = reject_all_rules("2")
    source = MESSY.replace("SELECT 2,", "SELECT 3,") + " UNION ALL SELECT 3, '2026-01-02', 'Goa'"
    result = w.run("load", **params, SELECT_QUERY=source, load_rules=rules)
    assert (result.source_count, result.insert_count, result.reject_count) == (7, 3, 2)
    assert result.duplicate_count == 2
    assert loaded(w, target) == [
        (1, date(2026, 1, 31), "Pune"),
        (3, date(2026, 1, 3), "Goa"),
        (4, date(2026, 1, 4), "Leh"),
    ]
    assert [row[3] for row in set_aside(w, target)] == [
        "bad_date: expected iso 8601 date (yyyy-mm-dd)",
        "null_key: null in merge_key",
    ]

    replay = w.run("load", **params, SELECT_QUERY=source, load_rules=rules)
    assert (replay.insert_count, replay.update_count, replay.duplicate_count) == (0, 0, 2)
    assert len(loaded(w, target)) == 3

    unique = "SELECT CAST(1 AS BIGINT) AS id, '2026-01-31' AS order_date, 'Pune' AS city"
    assert w.run("load", **params, SELECT_QUERY=unique, load_rules=rules).duplicate_count == 0
    unmeasured = {k: v for k, v in params.items() if k != "MERGE_DEDUPE_ORDER"}
    assert (
        w.run("load", **unmeasured, SELECT_QUERY=unique, load_rules=rules).duplicate_count is None
    )
