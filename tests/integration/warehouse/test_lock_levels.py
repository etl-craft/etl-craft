"""What a steward's row locks, what it clears, and where a locked row's source changes go."""

import json

import pytest
from sqlalchemy import text

from etl_craft.core.enums import RunStatus
from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.load_rules import LoadRule
from etl_craft.warehouse.connection import warehouse_dialect
from fixtures.metadata import add_source_column
from fixtures.sql_warehouse import warehouses
from fixtures.stewardship import configure_upload_world, drive_upload, submit

EVERY = warehouses("duckdb", "postgres", "trino_iceberg", "duckdb_iceberg")
BOTH = pytest.mark.parametrize("kind", ["SCD1_MERGE", "SCD2_MERGE"])
COLUMNS = ("id", "name", "amount", "due", "LOCK_LEVEL", "BLANK_COLUMNS")

LOADER = """
from sqlalchemy import text
from etl_craft.scripting import ScriptResult, UploadReader

COLUMNS = {columns!r}

def run(task):
    written = 0
    with task.warehouse() as engine, engine.begin() as conn:
        for upload in task.uploads:
            rows = UploadReader(upload, "CSV").rows()
            header = next(rows)
            for row in rows:
                cells = dict(zip(header, row, strict=True))
                blank = [name for name, value in cells.items() if value == "#BLANK#"]
                values = {{
                    name: None if cells.get(name) in ("", "#BLANK#") else cells.get(name)
                    for name in COLUMNS
                }}
                values["BLANK_COLUMNS"] = "|".join(blank) or None
                conn.execute(
                    text(
                        "INSERT INTO {landing} (" + ",".join(COLUMNS) + ",UPLOAD_ID) VALUES ("
                        + ",".join(":" + name for name in COLUMNS) + ",:upload)"
                    ),
                    values | {{"upload": upload.upload_id}},
                )
                written += 1
    return ScriptResult(row_count=written)
"""


def row(key, name=None, amount=None, due=None, **controls):
    """Return one typed SELECT; ``controls`` adds LOCK_LEVEL or BLANK_COLUMNS."""

    def cast(value, kind):
        return f"CAST({'NULL' if value is None else repr(value)} AS {kind})"

    columns = {
        "id": cast(key, "INTEGER"),
        "name": cast(name, "VARCHAR(30)"),
        "amount": cast(amount, "INTEGER"),
        "due": cast(due, "DATE"),
        "UPLOAD_ID": "CAST(NULL AS BIGINT)",
    } | {control: cast(value, "VARCHAR(60)") for control, value in controls.items()}
    return "SELECT " + ", ".join(f"{value} AS {column}" for column, value in columns.items())


class Stewarded:
    """One merge target written by a feed task and by real steward uploads."""

    def __init__(self, w, kind, **params):
        self.w, self.owner = configure_upload_world(w, kind)
        self.kind = kind
        w.setup("people", row(1, "a", 1, "2026-01-01"), kind)
        string = warehouse_dialect(w.config).string_type
        landing = w.name("people_landing")
        w.execute(
            f"CREATE TABLE {landing} "
            f"({', '.join(f'{name} {string}' for name in COLUMNS)},UPLOAD_ID BIGINT)"
        )
        root = w.config.project_dir
        (root / "python_scripts/load.py").write_text(
            LOADER.format(columns=COLUMNS, landing=landing)
        )
        (root / "validation_scripts/check.py").write_text(
            "def validate(task):\n    list(task.reader.rows())\n"
        )
        self.merge = {
            "SQL_ACTION": kind,
            "TARGET_OBJECT": f"{w.schema}.people",
            "MERGE_KEY": "id",
            "MERGE_COMPARE_COLUMNS": "name|amount|due",
        }
        with w.engine_db.connect() as conn:
            w.tasks["apply"] = conn.execute(
                text("SELECT TASK_ID AS task FROM CFG_TASKS WHERE TASK_CODE='apply'")
            ).scalar_one()
        controls = "LOCK_LEVEL" + (",BLANK_COLUMNS" if params else "")
        w.task(
            "apply",
            **self.merge,
            **params,
            MERGE_DEDUPE_ORDER="UPLOAD_ID ASC",
            SELECT_QUERY=f"SELECT CAST(id AS INTEGER) AS id,name,CAST(amount AS INTEGER) AS amount,"
            f"CAST(due AS DATE) AS due,UPLOAD_ID,{controls} FROM {landing} "
            "WHERE UPLOAD_ID IN ($$upload_ids)",
        )
        self._only_uploads()

    def _only_uploads(self):
        """Keep the pipeline's own run to the upload tasks."""
        with self.w.engine_db.begin() as conn:
            conn.execute(
                text(
                    "UPDATE CFG_TASKS SET ACTIVE_FLAG='N' "
                    "WHERE TASK_CODE NOT IN ('validate_file','land','apply')"
                )
            )

    def feed(self, *rows, load_rules=(), **params):
        result = self.w.run(
            "feed",
            load_rules=load_rules,
            **self.merge,
            **params,
            SELECT_QUERY=" UNION ALL ".join(rows),
        )
        self._only_uploads()
        return result

    def upload(self, *files, status=RunStatus.SUCCESS):
        """Merge ``files`` in one run, and return its error message."""
        from etl_craft.controller.uploads import admit_pending

        w = self.w
        first = None
        if len(files) > 1:  # Files that arrive during a run wait, and are taken together.
            first = submit(self.owner, "alice", b"id|name\n")
        receipts = [submit(self.owner, "alice", content) for content in files]
        if first is not None:
            drive_upload(w, first["pipeline_run_id"])
            admit_pending(self.owner)
        with w.engine_db.connect() as conn:
            run = conn.execute(
                text("SELECT PIPELINE_RUN_ID AS run FROM AUD_UPLOADS WHERE UPLOAD_ID=:id"),
                {"id": receipts[0]["upload_id"]},
            ).scalar_one()
        outcome = drive_upload(w, run)
        with w.engine_db.connect() as conn:
            message = conn.execute(
                text(
                    "SELECT ERROR_MESSAGE AS message FROM AUD_TASK_RUN_LOG "
                    "WHERE PIPELINE_RUN_ID=:run AND STATUS='FAILED'"
                ),
                {"run": run},
            ).scalar()
        assert outcome.status == status, message
        return message

    def values(self, key):
        found = self.w.rows(
            f"SELECT name,amount,CAST(due AS VARCHAR(10)) FROM {self.w.name('people')} "
            f"WHERE id={key} AND ACTIVE_FLAG='Y'"
        )
        assert len(found) == 1, found
        return tuple(found[0])

    def locked(self, key):
        raw = self.w.rows(
            f"SELECT ETL_PROTECTION FROM {self.w.name('people')} WHERE id={key} AND ACTIVE_FLAG='Y'"
        )[0][0]
        return {c for c, cell in json.loads(raw)["cells"].items() if cell["locked"]}

    def rejects(self):
        return [
            tuple(found)
            for found in self.w.rows(
                "SELECT id,name,amount,due,REJECT_REASON "
                f"FROM {self.w.name('people')}__rejects ORDER BY id"
            )
        ]


@EVERY
@BOTH
def test_each_lock_level_decides_what_later_source_rows_may_change(sql_world, kind):
    s = Stewarded(sql_world, kind)
    s.feed(row(1, "a", 1), row(2, "b", 2))
    s.upload(
        b"id|name|amount|LOCK_LEVEL\n1|row|1|ROW\n2|cells|2|column\n3|open|3|NONE\n"
        b"4|default|4|\n5|new row|5|ROW\n"
    )
    everything = {"id", "name", "amount", "due"}
    assert [s.locked(key) for key in range(1, 6)] == [{"*"}, everything, set(), everything, {"*"}]

    result = s.feed(*(row(key, "feed", key * 10, "2026-05-05") for key in range(1, 6)))
    assert [s.values(key)[:2] for key in range(1, 6)] == [
        ("row", 1),
        ("cells", 2),
        ("feed", 30),
        ("default", 4),
        ("new row", 5),
    ]
    reason = "ROW_LOCKED: row locked by alice"
    held = [("1", "feed", "10", "2026-05-05", reason), ("5", "feed", "50", "2026-05-05", reason)]
    assert result.reject_count == 2 and result.source_count == 5
    assert s.rejects() == held

    # A second try of the task run replaces its rows; an unchanged source row is not a reject.
    again = s.feed(row(1, "row", 1), row(5, "feed", 50, "2026-05-05"))
    assert again.reject_count == 1 and s.rejects() == held[1:]

    # An unlocked row takes source changes again, and nothing held back earlier is replayed.
    s.upload(b"id|name|amount|LOCK_LEVEL\n5|new row|5|NONE\n")
    assert s.values(5) == ("new row", 5, None)
    result = s.feed(row(5, "after", 55))
    assert result.reject_count == 0 and s.rejects() == []
    assert s.values(5) == ("after", 55, None)


@EVERY
def test_a_partial_upload_keeps_clears_and_locks_only_the_cells_it_gives(sql_world):
    s = Stewarded(sql_world, "SCD1_MERGE", PRESERVE_TARGET="true")
    s.feed(row(1, "a", 1, "2026-01-01"), row(2, "b", 2, "2026-02-02"))
    s.upload(b"id|name|amount|due\n1||100|#BLANK#\n2|bee||\n3|new|#BLANK#|\n")
    assert s.values(1) == ("a", 100, None)
    assert s.values(2) == ("bee", 2, "2026-02-02")
    assert s.values(3) == ("new", None, None)
    assert s.locked(1) == {"id", "amount", "due"}
    assert s.locked(2) == {"id", "name"}
    assert s.locked(3) == {"id", "name", "amount"}
    # The next merge checks each row's fingerprint, so a wrongly recorded kept value fails here.
    s.feed(*(row(key, "feed", 7, "2026-07-07") for key in (1, 2, 3)))
    assert s.values(1) == ("feed", 100, None)
    assert s.values(2) == ("bee", 7, "2026-07-07")
    assert s.values(3) == ("new", None, "2026-07-07")
    # Two files correct different cells of one row, and both corrections stay.
    s.upload(b"id|name\n1|ann\n", b"id|due\n1|2026-09-09\n")
    assert s.values(1) == ("ann", 100, "2026-09-09")
    assert s.locked(1) == {"id", "name", "amount", "due"}


@EVERY
def test_a_feed_clears_cells_on_a_target_nobody_locked(sql_world):
    s = Stewarded(sql_world, "SCD1_MERGE")
    s.feed(row(1, "a", 1, "2026-01-01"), row(2, "b", 2))
    result = s.feed(
        row(1, BLANK_COLUMNS="amount"), row(2, BLANK_COLUMNS=None), PRESERVE_TARGET="true"
    )
    assert (result.update_count, result.insert_count) == (1, 0)
    assert s.values(1) == ("a", None, "2026-01-01")
    assert s.values(2) == ("b", 2, None)
    assert "blank_columns" not in sql_world.columns("people")


@EVERY
@pytest.mark.parametrize(
    ("staged", "preserve", "expected"),
    [
        (row(1, BLANK_COLUMNS="id"), "true", ("MERGE_KEY column id", "validation script")),
        (row(1, BLANK_COLUMNS="nme"), "true", ("names nme", "name, amount, due", "correct")),
        (row(1, "x", BLANK_COLUMNS="name"), "true", ("1 row(s) name name", "return NULL")),
        (
            row(1, BLANK_COLUMNS="name"),
            "false",
            ("PRESERVE_TARGET=true", "remove BLANK_COLUMNS"),
        ),
        (row(1, LOCK_LEVEL="row"), "true", ("LOCK_LEVEL='row'", "ROW, COLUMN, NONE or NULL")),
    ],
)
def test_a_control_the_merge_cannot_follow_is_refused_before_any_write(
    sql_world, staged, preserve, expected
):
    s = Stewarded(sql_world, "SCD1_MERGE")
    s.feed(row(1, "a", 1))
    with pytest.raises(SqlGuardError) as refusal:
        s.feed(staged, PRESERVE_TARGET=preserve)
    for part in ("P.feed", *expected):
        assert part in str(refusal.value)
    assert s.values(1) == ("a", 1, None)


@warehouses("duckdb", "postgres")
def test_an_empty_cell_in_a_not_null_column_keeps_the_target_value(sql_world):
    s = Stewarded(sql_world, "SCD1_MERGE", PRESERVE_TARGET="true")
    s.feed(row(1, "a", 1))
    sql_world.execute(f"ALTER TABLE {sql_world.name('people')} ALTER COLUMN name SET NOT NULL")
    with sql_world.engine_db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO CFG_LOAD_RULES (PIPELINE_ID,TASK_ID,PROBLEM,ACTION,ACTIVE_FLAG) "
                "VALUES (:p,:t,'NULL_VALUE','FAIL','Y')"
            ),
            {"p": sql_world.pipeline_id, "t": sql_world.tasks["apply"]},
        )
    s.upload(b"id|amount\n1|2\n")
    assert s.values(1) == ("a", 2, None)
    for refused in (b"id|amount\n2|3\n", b"id|name|amount\n1|#BLANK#|3\n"):
        assert "NULL_VALUE" in s.upload(refused, status=RunStatus.FAILED)
    assert s.values(1) == ("a", 2, None)


@EVERY
def test_rows_rejected_by_a_rule_and_by_a_lock_are_kept_together(sql_world):
    s = Stewarded(sql_world, "SCD1_MERGE")
    s.feed(row(1, "a", 1), row(2, "b", 2))
    s.upload(b"id|name|amount|LOCK_LEVEL\n1|a|1|ROW\n")
    rule = LoadRule(None, LoadProblem.NULL_KEY, LoadAction.REJECT)
    result = s.feed(row(1, "one", 1), row(2, "ok", 2), row(None, "lost", 3), load_rules=(rule,))
    assert result.reject_count == 2
    assert sorted((name, reason.split(":")[0]) for _, name, _, _, reason in s.rejects()) == [
        ("lost", "NULL_KEY"),
        ("one", "ROW_LOCKED"),
    ]
    assert s.values(1)[0] == "a" and s.values(2)[0] == "ok"


@warehouses("duckdb", "postgres", "trino_iceberg")
def test_every_file_of_one_run_keeps_its_rejected_rows(sql_world):
    s = Stewarded(sql_world, "SCD1_MERGE")
    with sql_world.engine_db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO CFG_LOAD_RULES (PIPELINE_ID,TASK_ID,PROBLEM,ACTION,ACTIVE_FLAG) "
                "VALUES (:p,:t,'NULL_KEY','REJECT','Y')"
            ),
            {"p": sql_world.pipeline_id, "t": sql_world.tasks["apply"]},
        )
    s.upload(b"id|name\n1|kept\n|first\n", b"id|name\n|second\n")
    assert sorted(found[1] for found in s.rejects()) == ["first", "second"]
    assert s.values(1)[0] == "kept"


@warehouses("duckdb", "postgres")
def test_a_declared_not_null_column_the_target_lacks_is_a_plain_null_problem(sql_world):
    s = Stewarded(sql_world, "SCD1_MERGE")
    s.feed(row(1, "a", 1))
    with sql_world.engine_db.begin() as conn:
        column = add_source_column(conn, sql_world.name("people"), "region", "VARCHAR(10)", 90)
        conn.execute(
            text("UPDATE CFG_COLUMNS SET IS_NULLABLE='N' WHERE COLUMN_ID=:id"), {"id": column}
        )
    rule = LoadRule(None, LoadProblem.NULL_VALUE, LoadAction.FAIL)
    select = row(1, "a", 2) + ", CAST(NULL AS VARCHAR(10)) AS region"
    with pytest.raises(SqlGuardError, match="region NULL_VALUE"):
        s.feed(select, load_rules=(rule,), PRESERVE_TARGET="true", SCHEMA_EVOLUTION="true")
    assert s.values(1) == ("a", 1, None)
