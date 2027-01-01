"""Standing-entry state and crash recovery use the same contracts on each warehouse."""

import multiprocessing

import pytest
from sqlalchemy import text

from etl_craft.core.enums import ActionName
from etl_craft.core.errors import ConfigurationError, HandlerError, SqlGuardError
from fixtures.actions import act
from fixtures.erasure import erasure_world as erasure_world
from fixtures.erasure import killed_erasure
from fixtures.sql_warehouse import everywhere

KEY = "private-world-key"


@everywhere
@pytest.mark.parametrize("write_action", ["DROP", "ANONYMIZE"])
def test_preview_resends_lift_double_lift_and_registration(erasure_world, write_action):
    from etl_craft.core.enums_privacy import ErasureAction

    action = ErasureAction(write_action)
    ctx, w = erasure_world
    args = {
        "table": w.name("landing"),
        "column": "person",
        "value": KEY,
        "reason": "request",
        "action": action,
    }
    preview = act(ctx, ActionName.ERASE, **args, dry_run=True)
    assert sum(t.rows for t in preview.tables) == 2
    with ctx.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_ERASURE_SUBJECTS")).scalar_one() == 0
    assert sum(t.rows for t in act(ctx, ActionName.ERASE, **args).tables) == 2
    assert sum(t.rows for t in act(ctx, ActionName.ERASE, **args).tables) == 0
    assert w.rows(f"SELECT person,n FROM {w.name('landing')} ORDER BY n") == [("retained", 1)]
    assert w.rows(f"SELECT renamed,n FROM {w.name('copied')} ORDER BY n") == [("retained", 1)]

    def resend():
        w.run(
            "land",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT="landing",
            SELECT_QUERY=f"SELECT '{KEY}' AS person, 3 AS n UNION ALL SELECT NULL, 4",
        )
        w.run(
            "copy",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT="copied",
            SELECT_QUERY=f"SELECT person AS renamed,n FROM {w.name('landing')}",
        )

    resend()
    expected = [(None, 3), (None, 4)] if action == ErasureAction.ANONYMIZE else [(None, 4)]
    assert w.rows(f"SELECT person,n FROM {w.name('landing')} ORDER BY n") == expected
    assert w.rows(f"SELECT renamed,n FROM {w.name('copied')} ORDER BY n") == expected
    # A repeated erasure must leave already-null identifiers alone.
    assert sum(t.rows for t in act(ctx, ActionName.ERASE, **args).tables) == 0
    assert w.rows(f"SELECT person,n FROM {w.name('landing')} ORDER BY n") == expected
    assert w.rows(f"SELECT renamed,n FROM {w.name('copied')} ORDER BY n") == expected
    lift_args = {key: value for key, value in args.items() if key != "action"}
    act(ctx, ActionName.ERASE, **lift_args, lift=True)
    with pytest.raises(HandlerError, match="already lifted"):
        act(ctx, ActionName.ERASE, **lift_args, lift=True)
    resend()
    assert w.rows(f"SELECT person FROM {w.name('landing')} WHERE n=3") == [(KEY,)]
    listed = act(ctx, ActionName.ERASURE_LIST)
    assert listed.entries[0]["action"] == action and KEY not in str(listed)


@everywhere
def test_an_unregistered_target_does_not_trace_erasure_lineage(erasure_world, monkeypatch):
    from sqlalchemy import event

    from etl_craft.handlers import erasure

    ctx, w = erasure_world
    act(
        ctx, ActionName.ERASE, table=w.name("landing"), column="person", value=KEY, reason="request"
    )
    statements = []

    def capture(conn, cursor, sql, parameters, context, executemany):
        statements.append(sql)

    def no_trace(*args, **kwargs):
        pytest.fail("A managed write tried to trace project lineage")

    monkeypatch.setattr(erasure, "project_graph", no_trace)
    event.listen(ctx.engine, "before_cursor_execute", capture)
    try:
        w.run(
            "independent",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT="independent",
            SELECT_QUERY=f"SELECT '{KEY}' AS person",
        )
    finally:
        event.remove(ctx.engine, "before_cursor_execute", capture)
    assert w.rows(f"SELECT person FROM {w.name('independent')}") == [(KEY,)]
    register_reads = [sql for sql in statements if "SUBJECT_KEY AS subject_key" in sql]
    assert len(register_reads) == 1 and "TABLE_NAME=" in register_reads[0]


@everywhere
def test_anonymize_not_null_refuses_before_writing(erasure_world):
    from etl_craft.core.enums_privacy import ErasureAction

    ctx, w = erasure_world
    w.execute(
        f"CREATE TABLE {w.name('required_person')} (person {w.text_type} NOT NULL, n INTEGER)"
    )
    act(
        ctx,
        ActionName.ERASE,
        table=w.name("required_person"),
        column="person",
        value=KEY,
        reason="request",
        action=ErasureAction.ANONYMIZE,
    )
    with pytest.raises(
        SqlGuardError, match=r"required_person.person:.*make the column nullable or register DROP"
    ):
        w.run(
            "required",
            SQL_ACTION="APPEND_TABLE",
            TARGET_OBJECT="required_person",
            SELECT_QUERY=f"SELECT '{KEY}' AS person, 1 AS n",
        )
    assert w.rows(f"SELECT count(*) FROM {w.name('required_person')}") == [(0,)]


@everywhere
def test_missing_secret_and_unknown_objects_change_nothing(erasure_world, monkeypatch):
    ctx, w = erasure_world
    args = {"table": w.name("landing"), "column": "person", "value": KEY, "reason": "request"}
    monkeypatch.delenv("ERASURE_HMAC")
    with pytest.raises(ConfigurationError, match="Hmac_secret"):
        act(ctx, ActionName.ERASE, **args)
    monkeypatch.setenv("ERASURE_HMAC", "test-hmac-secret")
    for changed in ({"table": w.name("missing")}, {"column": "missing"}):
        with pytest.raises(HandlerError):
            act(ctx, ActionName.ERASE, **(args | changed))
    with ctx.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_ERASURE_SUBJECTS")).scalar_one() == 0
    assert w.rows(f"SELECT COUNT(*) FROM {w.name('landing')} WHERE person=:key", key=KEY) == [(1,)]


@everywhere
def test_process_loss_after_first_table_is_completed_by_repeating_erase(erasure_world):
    ctx, w = erasure_world
    w.warehouse.dispose()
    child = multiprocessing.get_context("spawn").Process(
        target=killed_erasure, args=(ctx.config, w.name("landing"), KEY)
    )
    try:
        child.start()
        child.join(60)
        assert child.exitcode == 137
    finally:
        if child.is_alive():
            child.kill()
            child.join(5)
    assert w.rows(f"SELECT COUNT(*) FROM {w.name('landing')} WHERE person=:key", key=KEY) == [(0,)]
    assert w.rows(f"SELECT COUNT(*) FROM {w.name('copied')} WHERE renamed=:key", key=KEY) == [(1,)]
    args = {"table": w.name("landing"), "column": "person", "value": KEY, "reason": "retry"}
    assert sum(t.rows for t in act(ctx, ActionName.ERASE, **args).tables) == 1


def test_snapshot_formats_report_old_versions_and_nothing_expires_them(erasure_world):
    import re

    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    from etl_craft.services.erasure import findings
    from fixtures.warehouse_retention import configure

    ctx, w = erasure_world
    args = {"table": w.name("landing"), "column": "person", "value": KEY, "reason": "request"}
    snapshots = f'{w.catalog}.{w.schema}."landing$snapshots"'
    if w.kind == "trino_iceberg":
        before = w.rows(f"SELECT snapshot_id FROM {snapshots} ORDER BY committed_at DESC")[0][0]
    statements: list[str] = []

    def spy(conn, cursor, statement, *rest):
        statements.append(statement)

    event.listen(Engine, "before_cursor_execute", spy)
    try:
        report = act(ctx, ActionName.ERASE, **args)
        coverage, unbounded = findings(ctx.engine, ctx.config)
    finally:
        event.remove(Engine, "before_cursor_execute", spy)
    # Erasure states physical retention; it never expires, restores or rolls back snapshots.
    side_effects = r"expire_snapshots|remove_orphan_files|rollback_to|\bRESTORE\b|\bVACUUM\b"
    assert not [s for s in statements if re.search(side_effects, s, re.IGNORECASE)]
    landing = next(t for t in report.tables if t.table == w.name("landing"))
    assert coverage == []
    if w.kind in {"postgres", "duckdb"}:
        assert (landing.old_versions, landing.bounded, landing.retention) == (None, None, None)
        assert unbounded == []
        return
    assert landing.old_versions == "Iceberg snapshots" and landing.bounded is False
    assert "no expiry bound is configured" in landing.retention
    assert "SNAPSHOT_RETENTION_DAYS" in landing.retention
    message = next(m for m in unbounded if m.startswith(w.name("landing")))
    assert "with no bounded expiry; expected a snapshot expiry bound" in message
    if w.kind != "trino_iceberg":
        return
    # The current table no longer holds the key, but the snapshot before erasure still does.
    assert w.rows(f"SELECT COUNT(*) FROM {w.name('landing')} WHERE person=:key", key=KEY) == [(0,)]
    old = f"SELECT COUNT(*) FROM {w.name('landing')} FOR VERSION AS OF {before} WHERE person=:key"
    assert w.rows(old, key=KEY) == [(1,)]
    configure(w, table="landing", SNAPSHOT_RETENTION_DAYS=7)
    bounded = act(ctx, ActionName.ERASE, **args, dry_run=True)
    landing = next(t for t in bounded.tables if t.table == w.name("landing"))
    assert landing.bounded is True and "older than 7 days" in landing.retention
    assert not [m for m in findings(ctx.engine, ctx.config)[1] if m.startswith(w.name("landing"))]
