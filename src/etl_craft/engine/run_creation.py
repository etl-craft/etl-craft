"""Create a run and pin its executable metadata and optional bundle in one statement."""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import uuid4

from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.elements import TextClause

from etl_craft.core.actor import Actor, sso_groups
from etl_craft.core.enums import RunStatus, TriggerKind, YesNo
from etl_craft.core.errors import ConfigurationError, RunStateError, StaleTransitionError
from etl_craft.core.full_refresh import FullRefresh
from etl_craft.engine import runlog, standing_pauses
from etl_craft.engine.metrics import lifecycle
from etl_craft.engine.queries import statement
from etl_craft.engine.reparses import admitted


def admit_run(conn: Connection, pipeline_run_id: int, actor: Actor) -> None:
    """Admit one queued run only while its pipeline has no active run."""
    from etl_craft.engine.transitions import actor_parameters, guard

    row = conn.execute(
        statement(conn, "transition_row_run"), {"row_id": pipeline_run_id}
    ).one_or_none()
    pipeline_id = None if row is None else int(row.pipeline_id)
    if pipeline_id is not None:
        standing_pauses.lock(conn, pipeline_id)
    try:
        with conn.begin_nested():
            guard(
                conn,
                "admit_run",
                "run",
                pipeline_run_id,
                "QUEUED; no active sibling",
                None,
                actor_parameters(actor),
            )
    except (IntegrityError, StaleTransitionError) as error:
        winner = None if pipeline_id is None else runlog.fetch_exclusive_run_id(conn, pipeline_id)
        # The unique index refuses only a run that is still queued.
        message, found = (
            (str(error), error.found_status)
            if isinstance(error, StaleTransitionError)
            else (
                f"pipeline_run_id={pipeline_run_id}: another run became active; "
                "leave this run queued",
                RunStatus.QUEUED,
            )
        )
        raise StaleTransitionError(message, winner_run_id=winner, found_status=found) from error


@dataclass(frozen=True)
class RunCreation:
    """The caller's immutable logical run identity and initial state."""

    run_date: date | None = None
    trigger_kind: str = TriggerKind.MANUAL
    run_key: str | None = None
    status: str = RunStatus.IN_PROGRESS
    upload_ids: tuple[int, ...] = ()
    full_refresh: FullRefresh | None = None


def create(conn: Connection, pipeline_id: int, actor: Actor, options: RunCreation) -> int:
    """Create an active run or a queued/skipped schedule with its exact key."""
    from etl_craft.engine.transitions import actor_parameters

    run_date, trigger_kind, run_key, status = (
        options.run_date,
        options.trigger_kind,
        options.run_key,
        options.status,
    )
    _validate(pipeline_id, status, trigger_kind)
    standing_pauses.lock(conn, pipeline_id)
    _upload_admission(conn, pipeline_id, options)
    reparse = (
        admitted(conn, pipeline_id)
        if conn.engine.get_execution_options().get("reparse_required")
        and status != RunStatus.SKIPPED
        else None
    )
    key = run_key or f"{trigger_kind.lower().replace('_', '-')}:{uuid4()}"
    try:
        with conn.begin_nested():
            query, plan_values = _creation_statement(conn, options.full_refresh)
            result = conn.execute(
                query,
                {
                    **actor_parameters(actor),
                    "pipeline_id": pipeline_id,
                    "use_reparse": reparse is not None,
                    "reparse_snapshot": None if reparse is None else reparse[0],
                    "reparse_version": None if reparse is None else reparse[1],
                    "reparse_bundle": None if reparse is None else reparse[2],
                    "use_bundles": bool(
                        conn.engine.get_execution_options().get("bundles_enabled", False)
                    ),
                    "sso_group_ids": json.dumps(sso_groups.get()),
                    "run_date": run_date or runlog.today(),
                    "status": status,
                    "end_date": datetime.now(UTC) if status == RunStatus.SKIPPED else None,
                    "ended_by": actor.name if status == RunStatus.SKIPPED else None,
                    "ended_by_kind": actor.kind.value if status == RunStatus.SKIPPED else None,
                    "backfill": YesNo.of(trigger_kind == TriggerKind.BACKFILL),
                    **plan_values,
                    "trigger_kind": trigger_kind,
                    "run_key": key,
                },
            )
            run_id = result.scalar_one_or_none()
            if run_id is None:
                raise ConfigurationError(
                    f"pipeline_id={pipeline_id}: Artifacts.Store is set but no "
                    f"bundle is published; "
                    "expected an admitted project bundle; run `etl-craft deploy` first"
                )
            if options.upload_ids:
                from etl_craft.engine.uploads import take_uploads

                take_uploads(conn, pipeline_id, int(run_id), options.upload_ids)
            if status != RunStatus.SKIPPED:
                standing_pauses.pin(conn, pipeline_id, int(run_id), actor)
            if status == RunStatus.SKIPPED:
                lifecycle(conn, "run", int(run_id), status)
            elif status == RunStatus.IN_PROGRESS:
                lifecycle(conn, "admission", int(run_id))
            return int(run_id)
    except IntegrityError as error:
        found = (
            conn.execute(
                statement(conn, "run_conflict"), {"pipeline_id": pipeline_id, "run_key": key}
            )
            .mappings()
            .one_or_none()
        )
        state = "invalid parent" if found is None else repr(dict(found))
        winner = None if found is None else int(found["pipeline_run_id"])
        raise StaleTransitionError(
            f"pipeline_id={pipeline_id}, run_key={key!r}: expected no active run and a new key, "
            f"owner=None; found {state}. Check run history before retrying.",
            winner_run_id=winner,
        ) from error


def _creation_statement(
    conn: Connection, plan: FullRefresh | None
) -> tuple[TextClause, dict[str, str]]:
    """Choose the creation statement and the values only a full refresh needs.

    A normal run keeps the statement that names no full-refresh column, so it still works on an
    Engine DB that has not applied that migration yet.
    """
    if plan is None:
        return statement(conn, "transition_create_run"), {}
    return (
        statement(conn, "transition_create_full_refresh_run"),
        {"full_refresh": YesNo.YES, "full_refresh_plan": plan.serialize()},
    )


def _upload_admission(conn: Connection, pipeline_id: int, options: RunCreation) -> None:
    """Admit uploaded files only to an active pipeline that takes uploads."""
    if not options.upload_ids:
        return
    pipeline = conn.execute(
        statement(conn, "stewardship_pipeline"), {"pipeline_id": pipeline_id}
    ).one_or_none()
    if pipeline is None or pipeline.stewardable_flag != YesNo.YES:
        raise RunStateError(
            f"pipeline {pipeline_id}: upload ids={options.upload_ids} on a non-stewardable "
            "pipeline; expected STEWARDABLE_FLAG=Y; select an active stewardable pipeline"
        )


def _validate(pipeline_id: int, status: str, trigger_kind: str) -> None:
    """Refuse invalid initial identities before taking admission locks."""
    if status not in {RunStatus.IN_PROGRESS, RunStatus.QUEUED, RunStatus.SKIPPED} or (
        status == RunStatus.SKIPPED
        and trigger_kind not in (TriggerKind.SCHEDULE, TriggerKind.BACKFILL)
    ):
        raise RunStateError(
            f"pipeline_id={pipeline_id}: initial status={status!r}; "
            "only schedules and backfills may start SKIPPED"
        )
    if trigger_kind not in set(TriggerKind):
        raise RunStateError(
            f"pipeline_id={pipeline_id}: invalid trigger_kind={trigger_kind!r}; "
            "use SCHEDULE, MANUAL, BACKFILL, ORCHESTRATOR or STAND_IN"
        )
