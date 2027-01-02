"""One SCD2 target written by a stewardable upload pipeline and a source feed pipeline."""

import json

import pytest
from sqlalchemy import text

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.enums import RunStatus
from etl_craft.execution.pipeline import run_pipeline
from fixtures.metadata import add_dependency, add_pipeline, add_source_column, add_task
from fixtures.stewardship import configure_upload_world, drive_upload, submit

SERVICE = SYSTEM_ACTOR.name


@pytest.fixture(params=["sqlite", "postgresql"])
def feed_world(sql_world, request):
    """The upload world's SCD2 target, plus a FEED pipeline that merges and deletes into it."""
    w = sql_world
    if request.param == "postgresql":
        from fixtures.scd_protection import use_postgres_engine

        use_postgres_engine(w, request)
    w, owner = configure_upload_world(w, "SCD2_MERGE")
    from etl_craft.warehouse.connection import warehouse_dialect

    string = warehouse_dialect(w.config).string_type
    w.execute(f"CREATE TABLE {w.name('feed')} (id INTEGER,name {string})")
    w.execute(f"CREATE TABLE {w.name('gone')} (id INTEGER)")
    with w.engine_db.begin() as conn:
        add_source_column(conn, w.name("feed"), "id", "INTEGER", 1)
        add_source_column(conn, w.name("feed"), "name", string, 2)
        add_source_column(conn, w.name("gone"), "id", "INTEGER", 1)
        pipeline = add_pipeline(conn, "FEED")
        merge = add_task(
            conn,
            pipeline,
            "merge_feed",
            "SQL",
            SQL_ACTION="SCD2_MERGE",
            TARGET_OBJECT=w.name("uploaded"),
            SELECT_QUERY=f"SELECT id,name,CAST(NULL AS BIGINT) AS UPLOAD_ID FROM {w.name('feed')}",
            MERGE_KEY="id",
            MERGE_COMPARE_COLUMNS="name",
        )
        delete = add_task(
            conn,
            pipeline,
            "delete_feed",
            "SQL",
            SQL_ACTION="DELETE_ROWS",
            TARGET_OBJECT=w.name("uploaded"),
            SELECT_QUERY=f"SELECT id FROM {w.name('gone')}",
            MERGE_KEY="id",
        )
        add_dependency(conn, pipeline, delete, merge)
    return w, owner


class Expected:
    """SCD2 history and human locks, computed from the rules rather than the engine."""

    def __init__(self):
        self.versions = []
        self.locked = set()

    def current(self, key):
        return next((v for v in self.versions if v["id"] == key and v["active"] == "Y"), None)

    def write(self, key, name, writer, upload):
        current = self.current(key)
        if current is not None and current["name"] == name:
            return
        if current is not None:
            current.update(active="N", updated=writer)
        self.versions.append(
            {
                "id": key,
                "name": name,
                "active": "Y",
                "deleted": "N",
                "created": writer,
                "updated": writer,
                "upload": upload,
            }
        )

    def upload(self, account, rows, upload, *, lock=True):
        for key, name in rows.items():
            self.write(key, name, account, upload)
            (self.locked.add if lock else self.locked.discard)(key)

    def feed(self, rows, gone=()):
        """Return the values a lock kept from the merge, and the rows it kept from deletion."""
        kept_values = kept_rows = 0
        for key, name in rows.items():
            current = self.current(key)
            if key in self.locked and current is not None:
                kept_values += current["name"] != name
                continue
            self.write(key, name, SERVICE, None)
        for key in gone:
            current = self.current(key)
            if key in self.locked:
                kept_rows += 1
            elif current is not None:
                current.update(active="N", deleted="Y", updated=SERVICE)
        return kept_values, kept_rows

    def history(self):
        return sorted(
            (
                (
                    v["id"],
                    v["name"],
                    v["active"],
                    v["deleted"],
                    v["created"],
                    v["updated"],
                    v["upload"],
                )
                for v in self.versions
            ),
            key=lambda row: row[0],
        )


def task_log(w, task_code):
    with w.engine_db.connect() as conn:
        log = conn.execute(
            text(
                "SELECT r.LOG_SUMMARY AS task_log FROM AUD_TASK_RUNS r "
                "JOIN CFG_TASKS t ON t.TASK_ID=r.TASK_ID "
                "WHERE t.TASK_CODE=:code ORDER BY r.TASK_RUN_ID DESC"
            ),
            {"code": task_code},
        ).first()
    lines = (log.task_log or "").splitlines()
    return dict(line.split(" = ", 1) for line in lines if " = " in line)


def run_feed(w, rows, gone=()):
    """Replace the feed's rows and deleted keys, then run FEED as the service."""
    w.execute(f"DELETE FROM {w.name('gone')}")
    for key in gone:
        w.execute(f"INSERT INTO {w.name('gone')} (id) VALUES (:id)", id=key)
    w.execute(f"DELETE FROM {w.name('feed')}")
    for key, name in rows.items():
        w.execute(f"INSERT INTO {w.name('feed')} (id,name) VALUES (:id,:name)", id=key, name=name)
    w.warehouse.dispose()
    with acting_as(SYSTEM_ACTOR):
        return run_pipeline(w.engine_db, w.config, "FEED")


def upload(w, owner, account, body):
    receipt = submit(owner, account, body)
    result = drive_upload(w, receipt["pipeline_run_id"])
    assert result.status == RunStatus.SUCCESS, result.message
    return receipt["upload_id"]


def history(w):
    """Every version of every key, in the order the merges wrote them."""
    return [
        tuple(row)
        for row in w.rows(
            "SELECT id,name,EC_ACTIVE_FLAG,EC_DELETE_FLAG,EC_CREATED_BY,EC_UPDATED_BY,UPLOAD_ID "
            f"FROM {w.name('uploaded')} ORDER BY id,EC_ROW_ID"
        )
    ]


def locked_keys(w):
    rows = w.rows(
        f"SELECT id,EC_PROTECTION FROM {w.name('uploaded')} "
        "WHERE EC_ACTIVE_FLAG='Y' AND EC_PROTECTION IS NOT NULL"
    )
    return {
        key
        for key, raw in rows
        if raw and any(cell.get("locked") for cell in json.loads(raw)["cells"].values())
    }


# Eight pipeline runs; on Trino Iceberg each takes over ten seconds.
@pytest.mark.timeout(300)
def test_upload_and_feed_share_one_scd2_target_through_the_real_pipelines(feed_world):
    w, owner = feed_world
    expected = Expected()

    def feed(rows, gone=()):
        result = run_feed(w, rows, gone)
        assert result.status == RunStatus.SUCCESS, result.message
        kept_values, kept_rows = expected.feed(rows, gone)
        assert task_log(w, "merge_feed").get("PROTECTED_VALUES", "0") == str(kept_values)
        if gone:
            assert task_log(w, "delete_feed").get("PROTECTED_ROWS", "0") == str(kept_rows)
        assert history(w) == expected.history()
        assert locked_keys(w) == expected.locked

    def steward(account, body, rows, *, lock=True):
        upload_id = upload(w, owner, account, body)
        expected.upload(account, rows, upload_id, lock=lock)
        assert history(w) == expected.history()
        assert locked_keys(w) == expected.locked

    # The feed creates keys 1 and 2; alice corrects 1 and inserts 3, both locked.
    feed({1: "feed-a", 2: "feed-b"})
    steward("alice", b"id|name\n1|alice-a\n3|alice-c\n", {1: "alice-a", 3: "alice-c"})
    # The feed's changes to locked keys are kept out and counted; key 2 versions.
    feed({1: "feed-a2", 2: "feed-b2", 3: "feed-c2"})
    # A second steward replaces the locked value, and the feed still cannot.
    steward("bob", b"id|name\n1|bob-a\n", {1: "bob-a"})
    feed({1: "feed-a3"})
    # LOCK_LEVEL=NONE releases key 1, and the next feed run owns it again.
    steward("alice", b"id|name|LOCK_LEVEL\n1|alice-final|NONE\n", {1: "alice-final"}, lock=False)
    # The same run deletes key 2 but not alice's locked key 3.
    feed({1: "feed-a4"}, gone=(2, 3))
    # The feed revives key 2 as a new version.
    feed({2: "feed-b5", 3: "feed-c5"})
    assert {row[0] for row in history(w) if row[3] == "Y"} == {2}


def test_feed_with_the_other_merge_action_is_refused_before_it_writes(feed_world):
    w, owner = feed_world
    upload(w, owner, "alice", b"id|name\n1|alice-a\n")
    before = history(w)
    with w.engine_db.begin() as conn:
        conn.execute(
            text(
                "UPDATE CFG_TASK_PARAMETERS SET PARAMETER_VALUE='SCD1_MERGE' "
                "WHERE PARAMETER_NAME='SQL_ACTION' AND TASK_ID="
                "(SELECT TASK_ID FROM CFG_TASKS WHERE TASK_CODE='merge_feed')"
            )
        )
    result = run_feed(w, {1: "feed-a", 2: "feed-b"})
    assert result.status == RunStatus.FAILED
    with w.engine_db.connect() as conn:
        message = conn.execute(
            text(
                "SELECT r.ERROR_MESSAGE AS message FROM AUD_TASK_RUNS r "
                "JOIN CFG_TASKS t ON t.TASK_ID=r.TASK_ID WHERE t.TASK_CODE='merge_feed'"
            )
        ).scalar_one()
    for expected in ("FEED.merge_feed (SCD1_MERGE)", "P.apply (SCD2_MERGE)", "same SQL_ACTION"):
        assert expected in message, message
    assert history(w) == before
