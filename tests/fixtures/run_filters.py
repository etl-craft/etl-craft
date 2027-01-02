"""The rows a failed run left behind reach the next run, on every warehouse."""

from uuid import uuid4

from sqlalchemy import text

from fixtures.business_rules import add_rule, run_rules
from fixtures.metadata import add_dependency

SINCE = {"PIPELINE_RUN_ID_FILTER": "SINCE_LAST_SUCCESS"}


def check_rows_since_last_success(w):
    """Merge, check and publish over four runs, the first of which fails after its merge."""
    from etl_craft.warehouse.connection import warehouse_dialect

    text_type = warehouse_dialect(w.config).string_type
    people, published = "people_" + uuid4().hex[:10], "published_" + uuid4().hex[:10]
    w.setup(people, "SELECT 1 AS person_id, 5 AS score", "SCD1_MERGE")
    for code in ("history", "rules", "publish"):
        w.task(code)
    with w.engine_db.begin() as conn:
        conn.execute(
            text("UPDATE CFG_TASKS SET TASK_TYPE='BUSINESS_RULES' WHERE TASK_ID=:id"),
            {"id": w.tasks["rules"]},
        )
        add_dependency(conn, w.pipeline_id, w.tasks["rules"], w.tasks["history"])
        add_dependency(conn, w.pipeline_id, w.tasks["publish"], w.tasks["rules"])
    add_rule(
        w,
        "negative",
        "SELECT person_id FROM $$rows_in_scope WHERE score < 0",
        key="person_id",
        target=people,
    )

    def merge(*rows):
        w.run(
            "history",
            SQL_ACTION="SCD1_MERGE",
            TARGET_OBJECT=people,
            SELECT_QUERY=" UNION ALL ".join(
                f"SELECT {i} AS person_id, {n} AS score" for i, n in rows
            ),
            MERGE_KEY="person_id",
            MERGE_COMPARE_COLUMNS="score",
        )
        w.finish("history")

    def publish(*, full_refresh=False):
        """Return who is published, and how many rows break the rule in this run."""
        flagged = run_rules(w, full_refresh=full_refresh, **SINCE).insert_count
        w.finish("rules")
        w.refresh_type = "FULL" if full_refresh else "INCREMENTAL"
        w.run(
            "publish",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT=published,
            SELECT_QUERY=f"SELECT person_id FROM {w.name(people)} WHERE $$pipeline_run_id_filter "
            f"AND CAST(person_id AS {text_type}) NOT IN ($$rule_flags(rules, REJECT))",
            **SINCE,
        )
        w.finish("publish")
        rows = w.rows(f"SELECT person_id FROM {w.name(published)} ORDER BY person_id")
        return [row[0] for row in rows], flagged

    merge((1, 5), (2, -3), (4, -9), (5, 9))
    w.new_run("FAILED")
    # Since then another pipeline wrote 4 and 5, and the merge finds 1 and 2 unchanged.
    w.execute(
        f"UPDATE {w.name(people)} SET ec_pipeline_id = ec_pipeline_id + 1000 WHERE person_id > 3"
    )
    merge((1, 5), (2, -3), (3, 7))
    assert publish() == ([1, 3], 1)
    w.new_run()
    merge((1, 5), (2, -3), (3, 7))
    assert publish() == ([], 0)
    # A full refresh reads every row, another pipeline's too, so its rules check all of them.
    w.new_run()
    merge((1, 5), (2, -3), (3, 7))
    assert publish(full_refresh=True) == ([1, 3, 5], 2)

    w.execute(f"DROP TABLE {w.name(published)}")
    w.execute(f"DROP TABLE {w.name(people)}")
