"""One merge target with every type of cell a steward corrects, a feed and real uploads."""

import json

from sqlalchemy import text

from etl_craft.core.enums import RunStatus
from fixtures.stewardship import configure_upload_world, drive_upload, submit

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


def row(w, key, name=None, amount=None, due=None, **controls):
    """Return one typed SELECT; ``controls`` adds LOCK_LEVEL or BLANK_COLUMNS."""

    def cast(value, kind):
        return w.typed("NULL" if value is None else repr(value), kind)

    columns = {
        "id": cast(key, "INTEGER"),
        "name": cast(name, "VARCHAR(30)"),
        "amount": cast(amount, "INTEGER"),
        "due": cast(due, "DATE"),
        "UPLOAD_ID": w.typed("NULL", "BIGINT"),
    } | {control: cast(value, "VARCHAR(60)") for control, value in controls.items()}
    return "SELECT " + ", ".join(f"{value} AS {column}" for column, value in columns.items())


class Stewarded:
    """One merge target written by a feed task and by real steward uploads."""

    def __init__(self, w, kind, **params):
        self.w, self.owner = configure_upload_world(w, kind)
        self.kind = kind
        w.setup("people", row(w, 1, "a", 1, "2026-01-01"), kind)
        string = w.text_type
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
            SELECT_QUERY=f"SELECT {w.typed('id', 'INTEGER')} AS id,name,"
            f"{w.typed('amount', 'INTEGER')} AS amount,"
            f"{w.typed('due', 'DATE')} AS due,UPLOAD_ID,{controls} FROM {landing} "
            "WHERE UPLOAD_ID IN ($$upload_ids)",
        )
        self._only_uploads()

    def row(self, key, *values, **controls):
        return row(self.w, key, *values, **controls)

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
                    "SELECT ERROR_MESSAGE AS message FROM AUD_TASK_RUNS "
                    "WHERE PIPELINE_RUN_ID=:run AND STATUS='FAILED'"
                ),
                {"run": run},
            ).scalar()
        assert outcome.status == status, message
        return message

    def values(self, key):
        found = self.w.rows(
            f"SELECT name,amount,{self.w.typed('due', 'VARCHAR(10)')} FROM {self.w.name('people')} "
            f"WHERE id={key} AND EC_ACTIVE_FLAG='Y'"
        )
        assert len(found) == 1, found
        return tuple(found[0])

    def locked(self, key):
        raw = self.w.rows(
            f"SELECT EC_PROTECTION FROM {self.w.name('people')} WHERE id={key} AND "
            f"EC_ACTIVE_FLAG='Y'"
        )[0][0]
        return {c for c, cell in json.loads(raw)["cells"].items() if cell["locked"]}

    def rejects(self):
        return [
            tuple(found)
            for found in self.w.rows(
                "SELECT id,name,amount,due,EC_REJECT_REASON "
                f"FROM {self.w.name('people')}__rejects ORDER BY id"
            )
        ]
