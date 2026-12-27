"""Explicit, attributed recovery of missing terminal attempt evidence."""

import logging
from collections.abc import Sequence
from functools import partial

from sqlalchemy import bindparam
from sqlalchemy.engine import Connection, Engine, Row

from etl_craft.config import ConnectorConfig
from etl_craft.core.enums import (
    AgentStatus,
    AttemptStatus,
    ControlAcknowledgement,
    EndingEvidenceKind,
)
from etl_craft.core.errors import LockTimeoutError, RunRefusedError, UsageError
from etl_craft.core.ownership import attempt_holder
from etl_craft.core.time import as_utc
from etl_craft.engine import controls
from etl_craft.engine.queries import statement
from etl_craft.engine.resource_locks import holder_tag
from etl_craft.execution.control_flow import process_ended, process_local_queries
from etl_craft.warehouse.fencing import require_absent
from etl_craft.warehouse.questions import ask

logger = logging.getLogger(__name__)


def recover_endings(
    engine: Engine,
    config: ConnectorConfig,
    selection: tuple[int | None, int | None],
    *,
    attest_ended: bool = False,
    reason: str | None = None,
) -> tuple[int, ...]:
    """Verify first, then append evidence without changing outcomes or checkpoints."""
    with engine.connect() as conn:
        attempts = (
            conn.execute(
                statement(conn, "reconcile_ending_attempts"),
                dict(zip(("pipeline_id", "task_id"), selection, strict=True))
                | {"attest_ended": attest_ended},
            )
            .scalars()
            .all()
        )
    recovered = []
    for attempt_id in attempts:
        if not reason or not reason.strip():
            raise UsageError(
                f"attempt {attempt_id}: ending evidence is missing; expected an operator "
                "reason; rerun reconcile --reason REASON, adding --attest-ended only "
                "when the original instance is gone"
            )
        with engine.connect() as conn:
            row, observed = _ended(conn, attempt_id, attest_ended)
        # Asked before the lock: an agent's claims and renewals wait for its registration.
        queries = ask(
            (engine, "ending", attempt_id),
            f"attempt {attempt_id}",
            partial(_query_checks, config, row, observed),
        ).result()
        with engine.begin() as conn:
            row, observed = _ended(conn, attempt_id, attest_ended, lock=True)
            checks = ("attempt_fenced", *queries)
            if row.lease_expires_at is not None and as_utc(row.lease_expires_at) < as_utc(
                row.observed_now
            ):
                checks += ("lease_expired",)
            if not observed:
                checks += ("original_instance_not_registered",)
            controls.observe_exit(
                conn,
                attempt_id,
                queries_ended=True,
                evidence=EndingEvidenceKind.VERIFIED if observed else EndingEvidenceKind.ATTESTED,
                reason=reason,
                checks=checks,
            )
            recovered.append(attempt_id)
    return tuple(recovered)


def _ended(
    conn: Connection, attempt_id: int, attest_ended: bool, *, lock: bool = False
) -> tuple[Row[tuple[object, ...]], bool]:
    """Return an attempt whose ending may be recorded, and whether its process was seen to end."""
    query, params = statement(conn, "reconcile_ending_identity"), {"attempt_id": attempt_id}
    row = conn.execute(query, params).one()
    if attest_ended:
        _fenced(row)
    if lock and row.token_digest is not None:
        conn.execute(
            statement(conn, "agent_registration_lock"), {"agent_id": int(row.owner_id)}
        ).all()
        row = conn.execute(query, params).one()
    observed = bool(row.process_observed) or process_ended(
        controls.affected(conn, (attempt_id,))[0]
    )
    _fenced(row, require_expiry=attest_ended or not observed)
    if not observed and not attest_ended:
        raise RunRefusedError(
            f"attempt {attempt_id}: process ending cannot be verified on host {row.host}; "
            "expected verified exit or explicit operator attestation; restore its "
            "original agent or use reconcile --attest-ended --reason REASON"
        )
    if not observed:
        _instance_gone(row)
    return row, observed


def confirm_source_queries(
    engine: Engine, config: ConnectorConfig, pipeline_ids: tuple[int, ...]
) -> tuple[int, ...]:
    """Record verified query endings for ended source attempts whose process exit is known.

    An attempt that ended while its warehouse was unreachable keeps the timestamp fence of
    every reader of its pipeline until its tagged queries are confirmed absent. A check that
    still cannot verify absence leaves the attempt as it was for the next reader. A warehouse
    that does not answer holds no reader up either; its late answers are still recorded.
    """
    with engine.connect() as conn:
        query = statement(conn, "window_unconfirmed_sources").bindparams(
            bindparam("pipeline_ids", expanding=True)
        )
        attempts = conn.execute(query, {"pipeline_ids": pipeline_ids}).scalars().all()
    if not attempts:
        return ()
    try:
        return ask(
            (engine, "source endings", pipeline_ids),
            f"ended source attempts {attempts}",
            partial(_confirm_sources, engine, config, attempts),
        ).result()
    except LockTimeoutError as error:
        logger.warning("%s", error)
        return ()


def _confirm_sources(
    engine: Engine, config: ConnectorConfig, attempts: Sequence[int]
) -> tuple[int, ...]:
    """Ask for each attempt with no Engine DB transaction open, and record what is confirmed."""
    confirmed = []
    for attempt_id in attempts:
        with engine.connect() as conn:
            row = conn.execute(
                statement(conn, "reconcile_ending_identity"), {"attempt_id": attempt_id}
            ).one()
        try:
            checks = _query_checks(config, row, observed=True)
        except LockTimeoutError as error:
            logger.warning("attempt_id=%s: queries not confirmed stopped: %s", attempt_id, error)
            continue
        with engine.begin() as conn:
            controls.acknowledge(
                conn,
                attempt_id,
                ControlAcknowledgement.QUERIES,
                reason="reader confirmed the ended source attempt's tagged queries absent",
                checks=checks,
            )
        confirmed.append(attempt_id)
    return tuple(confirmed)


def _query_checks(
    config: ConnectorConfig, row: Row[tuple[object, ...]], observed: bool
) -> tuple[str, ...]:
    """Confirm query absence independently of the attempt's recorded outcome."""
    checks = ("process_exit",) if observed else ()
    if observed and process_local_queries(config):
        return (*checks, "embedded_query_exit")
    tag = holder_tag(attempt_holder(row.attempt_id, row.token_digest or row.owner_id))
    try:
        require_absent(config, tag)
    except LockTimeoutError as error:
        raise LockTimeoutError(f"attempt {row.attempt_id}: {error}") from error
    return (*checks, "tagged_queries_absent")


def _fenced(row: Row[tuple[object, ...]], *, require_expiry: bool = True) -> None:
    if row.status in (AttemptStatus.CLAIMED, AttemptStatus.RUNNING, AttemptStatus.QUEUED) or (
        require_expiry
        and (
            row.lease_expires_at is None or as_utc(row.lease_expires_at) >= as_utc(row.observed_now)
        )
    ):
        raise RunRefusedError(
            f"attempt {row.attempt_id}: status={row.status}, lease={row.lease_expires_at}; "
            "expected an expired lease and terminal fence; stop/reconcile its owner before "
            "recording ending evidence"
        )


def _instance_gone(row: Row[tuple[object, ...]]) -> None:
    if row.registered_status in (None, AgentStatus.GONE):
        return
    if row.agent_instance_id is not None and row.registered_instance_id != row.agent_instance_id:
        return
    if (
        row.agent_instance_id is None
        and row.claimed_at is not None
        and (
            row.registered_at is not None
            and as_utc(row.registered_at) > as_utc(row.claimed_at)
            and row.registered_host != row.host
        )
    ):
        return
    raise RunRefusedError(
        f"attempt {row.attempt_id}: original instance {row.agent_instance_id or row.host} "
        "is still registered; expected its instance to be gone; drain and deregister the "
        "original agent before attesting, then supply the operator reason"
    )
