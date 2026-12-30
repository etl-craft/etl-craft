"""Immutable run inputs over the recorded executable definition."""

import json
from dataclasses import replace
from datetime import UTC, datetime

from sqlalchemy.engine import Connection

from etl_craft.core.actor import current_actor
from etl_craft.core.definitions import Definition
from etl_craft.core.errors import RunStateError
from etl_craft.engine.queries import statement


def recorded(conn: Connection, run_id: int) -> dict[str, dict[str, str]]:
    """Read only the exact run's immutable input record."""
    value = conn.execute(statement(conn, "run_overrides"), {"run_id": run_id}).scalar_one_or_none()
    return {} if value is None else json.loads(value)


def from_snapshot(
    snapshot: str, run_id: int, bundle_id: str | None, overrides: str | None, pipeline_id: int
) -> Definition:
    """Decode the base and its joined override record through one effective-value path."""
    return effective(
        Definition.read(snapshot, run_id, bundle_id),
        {} if overrides is None else json.loads(overrides),
        pipeline_id,
    )


def effective(
    definition: Definition, values: dict[str, dict[str, str]], pipeline_id: int
) -> Definition:
    """Overlay existing task parameters without changing the base image or current config."""
    if not values:
        return definition
    rows = dict(definition.rows)
    tasks = {
        str(row["task_code"]): row["task_id"]
        for row in rows["CFG_TASKS"]
        if row["pipeline_id"] == pipeline_id
    }
    changes = {}
    row_limits: dict[int, str] = {}
    for task, params in values.items():
        if task not in tasks:
            raise RunStateError(
                f"override task {task!r}: missing from pinned definition; start a "
                f"new run with compatible inputs"
            )
        task_id = tasks[task]
        assert isinstance(task_id, int)
        for name, value in params.items():
            if name == "ROW_LIMIT":
                row_limits[task_id] = value
            else:
                changes[task_id, name] = value
    parameters = []
    for row in rows["CFG_TASK_PARAMETERS"]:
        key = (row["task_id"], row["parameter_name"])
        parameters.append({**row, "parameter_value": changes.pop(key)} if key in changes else row)
    if changes:
        raise RunStateError(
            f"override parameters {list(changes)!r}: missing from pinned "
            f"definition; use existing task inputs"
        )
    rows["CFG_TASK_PARAMETERS"] = tuple(parameters)
    image = json.loads(definition.text)
    image["CFG_TASK_PARAMETERS"]["rows"] = parameters
    if row_limits:
        _apply_row_limits(rows, image, row_limits)
    return replace(definition, rows=rows, text=json.dumps(image, sort_keys=True))


def _apply_row_limits(
    rows: dict[str, tuple[dict[str, object], ...]],
    image: dict[str, dict[str, object]],
    row_limits: dict[int, str],
) -> None:
    if "CFG_LOAD_RULES" not in rows:
        raise RunStateError(
            "override ROW_LIMIT: pinned definition has no CFG_LOAD_RULES; "
            "deploy load_rules.csv first"
        )
    from etl_craft.core.enums_load_rules import LIMIT_REQUIRED_ACTIONS, LoadAction

    updated_rules: list[dict[str, object]] = []
    matched: set[int] = set()
    for row in rows["CFG_LOAD_RULES"]:
        tid = row["task_id"]
        if (
            isinstance(tid, int)
            and tid in row_limits
            and row.get("active_flag") == "Y"
            and LoadAction(str(row["action"])) in LIMIT_REQUIRED_ACTIONS
        ):
            updated_rules.append({**row, "row_limit": row_limits[tid]})
            matched.add(tid)
        else:
            updated_rules.append(row)
    missing = set(row_limits) - matched
    if missing:
        raise RunStateError(
            f"override ROW_LIMIT for task_ids={sorted(missing)!r}: no active load rule "
            "with a limit in the pinned definition; add a rule in load_rules.csv"
        )
    rows["CFG_LOAD_RULES"] = tuple(updated_rules)
    image["CFG_LOAD_RULES"]["rows"] = updated_rules


def store(
    conn: Connection,
    run_id: int,
    project_id: int,
    key: str | None,
    digest: str,
    values: dict[str, dict[str, str]],
) -> None:
    """Commit actor-attributed overrides in the run-admission transaction."""
    actor = current_actor()
    conn.execute(
        statement(conn, "run_overrides_insert"),
        {
            "run_id": run_id,
            "project_id": project_id,
            "request_key": key,
            "request_digest": digest,
            "overrides": json.dumps(values, sort_keys=True),
            "actor": actor.name,
            "actor_kind": actor.kind,
            "now": datetime.now(UTC),
        },
    )
