"""Staged controls of an upload or feed row that never become merge target columns.

``LOCK_LEVEL`` says what a steward's row locks. ``BLANK_COLUMNS`` names the cells, separated by
``|``, that ``PRESERVE_TARGET`` sets to NULL instead of keeping.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from etl_craft.core.enums_uploads import LockLevel
from etl_craft.core.errors import SqlGuardError
from etl_craft.dialects.warehouse.protection import KeptValues, blanked, filled_stage

if TYPE_CHECKING:
    from etl_craft.handlers.sql.context import ActionContext
    from etl_craft.handlers.sql.session import Session
    from etl_craft.handlers.sql.spec import SqlTask

LOCK_LEVEL = "lock_level"
BLANK_COLUMNS = "blank_columns"
CONTROLS = (LOCK_LEVEL, BLANK_COLUMNS)


def is_upload_control(name: str) -> bool:
    """Identify a staged control independently of identifier casing."""
    return name.lower() in CONTROLS


def has_blanks(names: Iterable[str]) -> bool:
    """Whether the staged columns can name cells to set to NULL."""
    return BLANK_COLUMNS in {name.lower() for name in names}


def target_problem(target: str, columns: Mapping[str, str]) -> str | None:
    """Reserve the controls only on managed merge targets, not on landing tables."""
    if found := [name.upper() for name in columns if is_upload_control(name)]:
        return (
            f"{target}: business column {', '.join(found)} is reserved for the upload control; "
            "rename the target column and update its declared columns and SELECT"
        )
    return None


def lock_levels(names: Iterable[str]) -> tuple[str, ...]:
    """Return the allowed values when the staged columns have ``LOCK_LEVEL``."""
    return tuple(LockLevel) if LOCK_LEVEL in {name.lower() for name in names} else ()


def check_controls(
    session: Session, stage: str, task: SqlTask, label: str, wrong_level: str | None
) -> None:
    """Refuse controls the merge cannot follow exactly, before any target write."""
    if wrong_level is not None:
        raise wrong_level_error(label, wrong_level)
    names = [name.lower() for name, _ in session.columns(stage)]
    if not has_blanks(names):
        return
    values = session.run(
        f"SELECT DISTINCT CAST(BLANK_COLUMNS AS {session.dialect.string_type}) AS value "
        f"FROM {stage} WHERE BLANK_COLUMNS IS NOT NULL",
        step="read the BLANK_COLUMNS values",
    )
    blanks = named_blanks(task, label, names, values.scalars())
    named = {column for columns in blanks.values() for column in columns}
    for column in sorted(named):
        both = f"s.{column} IS NOT NULL AND {blanked(column, session.dialect.string_type)}"
        if count := session.count(
            f"SELECT COUNT(*) FROM {stage} s WHERE {both}", step="cleared cells with a value"
        ):
            raise cleared_value_error(label, count, column)


def wrong_level_error(label: str, level: str) -> SqlGuardError:
    """Refuse a LOCK_LEVEL that names no lock."""
    return SqlGuardError(
        f"{label}: LOCK_LEVEL={level!r}; expected {', '.join(LockLevel)} or NULL; "
        "correct the uploaded file or the SELECT"
    )


def cleared_value_error(label: str, count: int, column: str) -> SqlGuardError:
    """Refuse cells that are cleared and given a value at once."""
    return SqlGuardError(
        f"{label}: {count} row(s) name {column} in BLANK_COLUMNS and also give it a "
        "value; return NULL for a cleared cell"
    )


def named_blanks(
    task: SqlTask, label: str, names: Iterable[str], values: Iterable[str]
) -> dict[str, frozenset[str]]:
    """Return the columns each BLANK_COLUMNS value clears, refusing any it cannot clear."""
    if not task.preserve_target:
        raise SqlGuardError(
            f"{label}: the SELECT returns BLANK_COLUMNS without PRESERVE_TARGET=true, where NULL "
            "already clears a value; set PRESERVE_TARGET=true or remove BLANK_COLUMNS"
        )
    keys = {key.lower() for key in task.merge_key}
    allowed = [
        n
        for n in names
        if n not in keys and not is_upload_control(n) and n not in {"ec_row_hash", "upload_id"}
    ]
    blanks = {
        value: frozenset(part.strip().lower() for part in value.split("|") if part.strip())
        for value in values
    }
    named = {column for columns in blanks.values() for column in columns}
    if locked := sorted(named & keys):
        raise SqlGuardError(
            f"{label}: BLANK_COLUMNS names the MERGE_KEY column {', '.join(locked)}, which cannot "
            "be cleared; refuse it in the validation script or remove it from BLANK_COLUMNS"
        )
    if unknown := sorted(named - set(allowed)):
        raise SqlGuardError(
            f"{label}: BLANK_COLUMNS names {', '.join(unknown)}; expected columns the SELECT "
            f"returns ({', '.join(allowed)}), separated by |; correct the names"
        )
    return blanks


def fill_and_protect(session: Session, action: ActionContext, stage: str) -> str:
    """Return the stage with the values the merge writes: kept, cleared and locked cells."""
    task, guard = action.task, session.protection
    names = tuple(name for name, _ in session.columns(stage) if name.lower() != "ec_row_hash")
    blanks = has_blanks(names)
    kept = KeptValues(task.preserve_target, session.dialect.string_type if blanks else None)
    if guard is not None and action.respect_protection:
        return guard.stage(stage, kept=kept, stamp=action.stamp)
    if not task.preserve_target or (guard is None and not blanks):
        return stage
    if guard is not None:
        guard.note_supplied(stage, kept)
    filled = session.create_scratch(
        session.scratch("filled"),
        filled_stage(stage, session.target, names, task.merge_key, kept),
        step="keep the target's values where the SELECT returns NULL",
    )
    session.drop(stage)
    return filled


def check_keys(task: str, keys: tuple[str, ...], compared: tuple[str, ...]) -> None:
    """Keep the controls out of stable business identities and comparison hashes."""
    if found := [name.upper() for name in (*keys, *compared) if is_upload_control(name)]:
        raise SqlGuardError(
            f"{task}: {found[0]} is an upload control, not a business key or comparison column; "
            "remove it from MERGE_KEY and MERGE_COMPARE_COLUMNS"
        )
