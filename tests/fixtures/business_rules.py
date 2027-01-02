"""Business-rule assertions shared by local and live warehouse acceptance."""

from dataclasses import replace
from uuid import uuid4

from etl_craft.core.text import qualify
from etl_craft.handlers import business_rules
from fixtures.metadata import add_table, insert


def add_rule(
    w, name, sql, *, sequence=1, key="order_id", rule_type="REJECT", target="orders", level="ROW"
):
    with w.engine_db.begin() as conn:
        return insert(
            conn,
            "INSERT INTO CFG_BUSINESS_RULES (RULE_NAME, PIPELINE_ID, TASK_ID, "
            "RULE_SQL, RULE_TYPE, RULE_KEY_COLUMN, TARGET_TABLE_ID, "
            "WAVE_NUMBER,RULE_LEVEL) VALUES "
            "(:name, :p, :t, :rule_sql, :type, :key, :target, :seq,:level)",
            "BUSINESS_RULE_ID",
            name=name,
            p=w.pipeline_id,
            t=w.tasks["rules"],
            rule_sql=sql,
            type=rule_type,
            key=key,
            target=add_table(conn, qualify(w.name(target), w.catalog)),
            seq=sequence,
            level=level,
        )


def run_rules(w, *, force=False, rerun=False, full_refresh=False, **params):
    task = w.task("rules", **params)
    context = replace(
        task, handler="BUSINESS_RULES", force=force, rerun=rerun, full_refresh=full_refresh
    )
    return business_rules.run(context, w.engine_db)


def rule_rejects(w, table, *columns):
    """The reasons and named columns of the rows copied into ``<table>__rejects``."""
    chosen = ", ".join(("ec_reject_reason", *columns))
    return sorted(w.rows(f"SELECT {chosen} FROM {w.name(table + '__rejects')}"), key=repr)


def check_business_rule_queries(w):
    target = f"etl_craft_rule_{uuid4().hex[:8]}"
    table = w.name(target)
    try:
        w.run(
            "rule_source",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT=table,
            SELECT_QUERY="SELECT 1 AS order_id, 7 AS amount "
            "UNION ALL SELECT 2, -1 UNION ALL SELECT 3, -2",
        )
        w.task("rules")
        queries = [
            "SELECT * FROM $$rows_in_scope",
            "SELECT order_id FROM $$rows_in_scope WHERE amount < 0",
            "WITH broken AS (SELECT * FROM $$rows_in_scope WHERE amount < 0) SELECT "
            "order_id FROM broken",
            "SELECT order_id FROM (SELECT order_id, ROW_NUMBER() OVER (ORDER BY "
            "order_id DESC) AS n FROM $$rows_in_scope) ranked WHERE n > 1",
            "SELECT t.order_id FROM $$rows_in_scope t JOIN (SELECT 1 AS g FROM "
            "$$rows_in_scope HAVING COUNT(*) > 1) g ON g.g = 1",
            f"SELECT t.order_id FROM $$rows_in_scope t LEFT JOIN {table} x ON "
            f"x.order_id=t.order_id AND x.amount > 0 WHERE x.order_id IS NULL",
        ]
        for index, query in enumerate(queries):
            add_rule(w, f"native_{index}", query, target=target)
        result = run_rules(w)
        assert result.insert_count == 14
        assert result.update_count == 0
        assert result.reject_count == 14
        assert ("BUSINESS_RULE: native_1", "2", "-1") in rule_rejects(
            w, target, "order_id", "amount"
        )
        for values in result.variables.values():
            assert values["dropped"] == 0
        w.execute(f"UPDATE {table} SET amount=9")
        corrected = run_rules(w, rerun=True)
        assert corrected.update_count == 6
        assert corrected.reject_count == len(rule_rejects(w, target)) == 8
        w.execute(f"DELETE FROM {table} WHERE order_id=3")
        retired = run_rules(w, rerun=True)
        assert retired.update_count == 3
        assert sum(value["gone"] for value in retired.variables.values()) == 2
    finally:
        w.execute(f"DROP TABLE IF EXISTS {table}")
        w.execute(f"DROP TABLE IF EXISTS {table}__rejects")


def check_rule_reject_types(w):
    """Copy a row whose columns are a reserved word, a list and bytes."""
    from sqlalchemy import text

    from etl_craft.warehouse.connection import warehouse_dialect

    nested, binary, quote = {
        "trino": ("ARRAY[1, 2]", "to_utf8('ab')", '"'),
        "postgres": ("ARRAY[1, 2]", "CAST('ab' AS BYTEA)", '"'),
        "snowflake": ("ARRAY_CONSTRUCT(1, 2)", "TO_BINARY('ab', 'UTF-8')", '"'),
        "databricks": ("ARRAY(1, 2)", "CAST('ab' AS BINARY)", "`"),
        "duckdb": ("[1, 2]", "CAST('ab' AS BLOB)", '"'),
    }[warehouse_dialect(w.config).sqlglot_dialect]
    table = f"etl_rule_types_{uuid4().hex[:8]}"
    try:
        # Another tool made this table: a managed task refuses to create such a column.
        w.execute(
            f"CREATE TABLE {w.name(table)} AS SELECT 1 AS id, 7 AS {quote}order{quote}, "
            f"{nested} AS parts, {binary} AS raw_bytes, {w.pipeline_run_id} AS ec_pipeline_run_id"
        )
        w.task("rules")
        with w.engine_db.begin() as conn:
            conn.execute(text("UPDATE CFG_BUSINESS_RULES SET ACTIVE_FLAG='N'"))
        add_rule(w, "every_row", "SELECT id FROM $$rows_in_scope", key="id", target=table)
        assert run_rules(w).reject_count == 1
        ((_, key, order, parts, raw),) = rule_rejects(
            w, table, "id", f"{quote}order{quote}", "parts", "raw_bytes"
        )
        assert (key, order) == ("1", "7")
        assert "".join(parts.split()) in {"[1,2]", "{1,2}"}
        assert raw
    finally:
        w.execute(f"DROP TABLE IF EXISTS {w.name(table)}")
        w.execute(f"DROP TABLE IF EXISTS {w.name(table)}__rejects")


def check_table_business_rules(w):
    """Check both types, scopes and outcomes through one query on each supported cloud."""
    from sqlalchemy import text

    from etl_craft.core.errors import HandlerError
    from etl_craft.warehouse.connection import warehouse_dialect

    string_type = warehouse_dialect(w.config).string_type
    target = f"etl_table_rule_{uuid4().hex[:8]}"
    try:
        w.run(
            "table_source",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT=target,
            SELECT_QUERY="SELECT 1 AS order_id UNION ALL SELECT 2",
        )
        w.task("rules")
        for scoped in (True, False):
            for rule_type in ("REJECT", "REPORT"):
                for passed in ("Y", "N"):
                    with w.engine_db.begin() as conn:
                        conn.execute(text("UPDATE CFG_BUSINESS_RULES SET ACTIVE_FLAG='N'"))
                    source = "$$rows_in_scope" if scoped else w.name(target)
                    rule = add_rule(
                        w,
                        f"{scoped}_{rule_type}_{passed}",
                        f"SELECT '{passed}' AS PASSED, "
                        f"CAST(COUNT(*) AS {string_type}) AS OBSERVED FROM {source}",
                        key=None,
                        level="TABLE",
                        rule_type=rule_type,
                        target=target,
                    )
                    try:
                        run_rules(w)
                    except HandlerError:
                        assert rule_type == "REJECT" and passed == "N"
                    else:
                        assert rule_type != "REJECT" or passed != "N"
                    with w.engine_db.connect() as conn:
                        row = conn.execute(
                            text(
                                "SELECT PASSED_FLAG AS passed,OBSERVED AS observed "
                                "FROM AUD_BUSINESS_RULE_RUNS WHERE BUSINESS_RULE_ID=:rule"
                            ),
                            {"rule": rule},
                        ).one()
                        assert (row.passed, row.observed) == (passed, "2")
                        assert (
                            conn.execute(
                                text("SELECT COUNT(*) FROM AUD_BUSINESS_RULE_FLAGS")
                            ).scalar_one()
                            == 0
                        )
    finally:
        w.execute(f"DROP TABLE IF EXISTS {w.name(target)}")
