"""Row protection on a generic warehouse, whose SQL has no common hash function.

Only rows that people or uploads wrote have a protection state there; every other row's
EC_PROTECTION is NULL. The rows with one are read, compared and fingerprinted in Python, so the
cost follows the number of edited rows, not the size of the load. Their decisions change the work
table, and the ordinary merge then writes it. Values stay in the database: a kept one is copied
there, so no driver can round it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from etl_craft.core.enums import ActorKind, SqlAction
from etl_craft.core.enums_protection import ProtectionKind
from etl_craft.core.enums_uploads import LockLevel
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.protection import ProtectionEvent
from etl_craft.core.protection_state import ProtectionRequest, RowProtection
from etl_craft.core.value_hashes import value_hash
from etl_craft.handlers.sql.protection import MERGES, contract_task, exists, refuse_replacement
from etl_craft.handlers.sql.protection_events import plan
from etl_craft.handlers.sql.protection_guard import (
    ProtectionGuard,
    drift_error,
    invalid_keys_error,
)
from etl_craft.handlers.sql.rejects import save
from etl_craft.handlers.sql.session import Session
from etl_craft.handlers.sql.spec import SqlTask
from etl_craft.handlers.sql.standard_stage import OUTCOME, create_stage
from etl_craft.handlers.sql.tables import check_target_audit
from etl_craft.handlers.sql.upload_controls import (
    BLANK_COLUMNS,
    LOCK_LEVEL,
    cleared_value_error,
    is_upload_control,
    named_blanks,
    wrong_level_error,
)

Blanks = Mapping[str, frozenset[str]]
"""The columns that each BLANK_COLUMNS value clears."""

_STATE = (
    "EC_ROW_ID",
    "EC_ACTIVE_FLAG",
    "EC_DELETE_FLAG",
    "EC_UPDATED_AT",
    "EC_PROTECTION",
    "EC_ROW_FINGERPRINT",
    "EC_PROTECTION_REQUEST_ID",
)


def bare(table: str) -> str:
    """Return the name that qualifies a table's columns where it has no alias."""
    return table.rsplit(".", 1)[-1]


def key_match(keys: Iterable[str], left: str, right: str) -> str:
    """Compare the merge key of two relations."""
    return " AND ".join(f"{left}.{key} = {right}.{key}" for key in keys)


class StandardGuard(ProtectionGuard):
    """The protected rows of one target, and what one write may do to them."""

    def __init__(self, session: Session, task: SqlTask) -> None:
        """Bind ``task``'s merge contract to the target's columns."""
        columns = tuple(name for name, _ in check_target_audit(session, task.action))
        super().__init__(session, task, columns)
        self.keys = tuple(key.lower() for key in task.merge_key)
        self.rows: dict[str, dict[str, Any]] = {}
        self._written: list[dict[str, object]] = []

    def enable(self, request: ProtectionRequest) -> None:
        """Start protecting a target whose keys tell its current rows apart."""
        relation, keys = self.session.relation, ", ".join(self.task.merge_key)
        nulls = " OR ".join(f"{key} IS NULL" for key in self.keys)
        active = " WHERE EC_ACTIVE_FLAG = 'Y'" if self._versioned else ""
        invalid = self.session.count(
            f"SELECT COUNT(*) FROM {relation} WHERE {nulls}", step="NULL business keys"
        ) + self.session.count(
            f"SELECT COUNT(*) FROM (SELECT {keys} FROM {relation}{active} GROUP BY {keys} "
            "HAVING COUNT(*) > 1) d",
            step="duplicate business keys",
        )
        if invalid:
            raise invalid_keys_error(self.session.target, invalid)
        self.activating = True
        self.request = request

    @property
    def _versioned(self) -> bool:
        return self.task.action == SqlAction.SCD2_MERGE

    def load(self, stage: str | None = None) -> None:
        """Read the protected rows, and those ``stage`` names, and check nobody else wrote them."""
        wanted = "t.EC_PROTECTION IS NOT NULL"
        if stage is not None:
            match = key_match(self.keys, "s", "t")
            wanted += f" OR EXISTS (SELECT 1 FROM {stage} s WHERE {match})"
        listed = ", ".join(f"t.{name} AS {name}" for name in (*self.business, *_STATE))
        found = self.session.run(
            f"SELECT {listed} FROM {self.session.relation} t WHERE {wanted}",
            step="read the protected rows",
        )
        versions: dict[str, list[dict[str, Any]]] = {}
        for mapping in found.mappings():
            row = {str(name).lower(): value for name, value in mapping.items()}
            state = row["ec_protection"]
            if state is not None and row["ec_row_fingerprint"] != self._fingerprint(row, state):
                raise drift_error(self.session.target)
            versions.setdefault(self._key(row), []).append(row)
        for key, rows in versions.items():
            self._remember(key, max(rows, key=_currency))

    def _remember(self, key: str, row: dict[str, Any]) -> None:
        state = RowProtection.load(row["ec_protection"], self.contract, self.session.target)
        self.rows[key] = row
        self.stamps[key] = row["ec_protection_request_id"]
        self.know(key, state, {name: value_hash([row[name]]) for name in self.business})

    def _key(self, row: Mapping[str, object]) -> str:
        return value_hash(row[key] for key in self.keys)

    def _fingerprint(self, row: Mapping[str, object], state: str) -> str:
        return value_hash([*(row[name] for name in self.business), state])

    def _bound_key(self, row: Mapping[str, object]) -> dict[str, object]:
        return {f"etl_k{i}": row[key] for i, key in enumerate(self.keys)}

    @property
    def _is_key(self) -> str:
        return " AND ".join(f"{key} = :etl_k{i}" for i, key in enumerate(self.keys))

    def _staged(self, stage: str, *, every: bool) -> list[dict[str, Any]]:
        """Read the staged rows to decide on: ``every`` one, or those whose key is protected."""
        columns = [name for name, _ in self.session.columns(stage)]
        listed = ", ".join(f"s.{name} AS {name.lower()}" for name in columns)
        where = "" if every else f" WHERE {self._protected(stage)}"
        rows = self.session.run(
            f"SELECT {listed} FROM {stage} s{where}", step="read the staged rows to compare"
        )
        return [{str(k).lower(): v for k, v in row.items()} for row in rows.mappings()]

    def _protected(self, stage: str) -> str:
        return (
            f"EXISTS (SELECT 1 FROM {self.session.relation} t WHERE "
            f"{key_match(self.keys, 't', 's')} AND t.EC_PROTECTION IS NOT NULL)"
        )

    def apply(self, stage: str, blanks: Blanks, stamp: Mapping[str, object]) -> None:
        """Take out of ``stage`` what locks hold back, and record what the merge will write.

        A person's upload writes over every lock.
        """
        request = self.request
        assert request is not None
        uploaded = request.upload_id is not None
        respect = request.actor.kind != ActorKind.USER
        self.load(stage if uploaded else None)
        staged = self._staged(stage, every=uploaded)
        incoming, written = [], {}
        held: list[dict[str, object]] = []
        kept: dict[str, list[dict[str, object]]] = {}
        for row in staged:
            key = self._key(row)
            values, given = self._kept(row, self.rows.get(key), blanks)
            if uploaded and self.task.preserve_target:
                self.supplied[key] = given
            if respect and key in self.states:
                if reason := self._row_locked(key, values):
                    held.append({**self._bound_key(row), "etl_why": reason})
                    continue
                for name in self._locked_cells(key, values):
                    values[name] = self.rows[key][name]
                    kept.setdefault(name, []).append(
                        {**self._bound_key(row), "etl_row_id": self.rows[key]["ec_row_id"]}
                    )
            found = self._compared(key, values, row, every=uploaded)
            if found["mutating"] or uploaded:
                incoming.append(found)
                written[key] = values
        if respect:
            self._set_aside(stage, held, stamp)
        for name, cells in kept.items():
            self.session.run_each(
                f"UPDATE {stage} SET {name} = (SELECT t.{name} FROM {self.session.relation} t "
                f"WHERE t.EC_ROW_ID = :etl_row_id) WHERE {self._is_key}",
                cells,
                step=f"keep the locked values of {name}",
            )
        self.session.conn.commit()
        self._plan(incoming, written)

    def _kept(
        self, row: dict[str, Any], current: dict[str, Any] | None, blanks: Blanks
    ) -> tuple[dict[str, Any], frozenset[str]]:
        """Return the values to write before any lock, and the columns the row itself gives."""
        cleared = blanks.get(row.get(BLANK_COLUMNS) or "", frozenset())
        given = frozenset(n for n in self.business if row[n] is not None or n in cleared)
        if not self.task.preserve_target or current is None:
            return {name: row[name] for name in self.business}, given
        return {name: (row if name in given else current)[name] for name in self.business}, given

    def _differing(self, key: str, values: Mapping[str, object]) -> list[str]:
        cells = self.rows[key]
        return [n for n in self.business if value_hash([values[n]]) != value_hash([cells[n]])]

    def _row_locked(self, key: str, values: Mapping[str, object]) -> str | None:
        """Return why a locked row's source row is held back: '-' when it changes nothing."""
        lock = self.states[key].cells.get("*", {})
        if not lock.get("locked"):
            return None
        differing = self._differing(key, values)
        if not differing:
            return "-"
        self.prevented_rows += 1
        self.prevented_values += len(differing)
        return f"ROW_LOCKED: row locked by {lock['actor']}"

    def _locked_cells(self, key: str, values: Mapping[str, object]) -> list[str]:
        cells = self.states[key].cells
        names = [n for n in self._differing(key, values) if cells[n].get("locked")]
        self.prevented_rows += bool(names)
        self.prevented_values += len(names)
        return names

    def _compared(
        self, key: str, values: Mapping[str, object], row: Mapping[str, Any], *, every: bool
    ) -> dict[str, Any]:
        """Fingerprint a row's values and say whether the merge will write them.

        An upload compares ``every`` business column, other writers MERGE_COMPARE_COLUMNS.
        """
        current = self.rows.get(key)
        compared = {name.lower() for name in self.task.merge_compare_columns}
        mutating = (
            current is None
            or current["ec_delete_flag"] == "Y"
            or (self._versioned and current["ec_active_flag"] != "Y")
            or any(every or name in compared for name in self._differing(key, values))
        )
        cells = {f"cell_{i}": value_hash([values[n]]) for i, n in enumerate(self.business)}
        return {
            "key_hash": key,
            "mutating": mutating,
            "lock_level": row.get(LOCK_LEVEL),
            **cells,
        }

    def _set_aside(
        self, stage: str, held: list[dict[str, object]], stamp: Mapping[str, object]
    ) -> None:
        """Move the rows a row lock keeps out into ``<target>__rejects``."""
        s = self.session
        names = [name for name, _ in s.columns(stage)]
        rejected = [row for row in held if row["etl_why"] != "-"]
        self.rejected_rows = len(rejected)
        table = stage
        if rejected:
            types = s.column_types(stage)
            shape = [(name, types[name.lower()]) for name in names]
            table = create_stage(s, [*shape, *OUTCOME.items()], "row_locked")
            listed = ", ".join(names)
            s.run_each(
                f"INSERT INTO {table} ({listed}, etl_action, etl_reason) "
                f"SELECT {listed}, 'REJECT', :etl_why FROM {stage} WHERE {self._is_key}",
                rejected,
                step="find the rows a row lock keeps out",
            )
        save(s, table, names, len(rejected), stamp)
        keys = [{k: v for k, v in row.items() if k != "etl_why"} for row in held]
        s.run_each(
            f"DELETE FROM {stage} WHERE {self._is_key}", keys, step="leave the locked rows out"
        )

    def _plan(
        self, incoming: Sequence[dict[str, Any]], written: Mapping[str, dict[str, Any]]
    ) -> None:
        """Record the events before the write, and keep the states that go with it."""
        if not incoming:
            return
        request = self.request
        assert request is not None
        events, changed = plan(self, incoming, request)
        if not events:
            return
        self.request_id = self.pending(events)
        for key, state, stamped in self.advance(incoming, changed, request):
            if key in changed:
                values = written[key]
                self._written.append(
                    {
                        **self._bound_key(values),
                        "etl_state": state,
                        "etl_print": self._fingerprint(values, state),
                        "etl_request": stamped,
                    }
                )

    def stamp(self) -> None:
        """Store the states beside the values the merge wrote, in its transaction."""
        if not self._written:
            return
        active = " AND EC_ACTIVE_FLAG = 'Y'" if self._versioned else ""
        relation = self.session.relation
        self.session.run_each(
            f"UPDATE {relation} SET EC_PROTECTION = :etl_state, EC_ROW_FINGERPRINT = "
            f":etl_print, EC_PROTECTION_REQUEST_ID = :etl_request WHERE {self._is_key}{active}",
            self._written,
            step="store who wrote and locked each value",
        )
        stored = int(
            self.session.run(
                f"SELECT COUNT(*) FROM {relation} WHERE EC_PROTECTION_REQUEST_ID = :etl_request",
                {"etl_request": self.request_id},
                step="check the stored states",
            ).scalar_one()
        )
        if stored != len(self._written):
            raise SqlGuardError(
                f"{self.session.target}: {stored} of {len(self._written)} written rows were found "
                "again by their MERGE_KEY; expected every one; use key columns whose values the "
                "database returns as they are stored"
            )

    def hold_back_deletes(self, stage: str, *, hard: bool) -> str | None:
        """Leave locked rows out of a delete, and record the other protected rows it removes."""
        self.load()
        events, held = [], []
        for row in self._staged(stage, every=False):
            key = self._key(row)
            locked = [cell for cell in self.states[key].cells.values() if cell.get("locked")]
            if locked:
                self.prevented_rows += 1
                self.prevented_values += len(locked)
                held.append(self._bound_key(row))
                continue
            current = self.rows[key]
            if hard or (current["ec_active_flag"] == "Y" and current["ec_delete_flag"] == "N"):
                kind = ProtectionKind.HARD_DELETE if hard else ProtectionKind.SOFT_DELETE
                nothing = (None,) * len(self.key_columns)
                events.append(ProtectionEvent(kind, key, self.key_columns, nothing))
        unique = list({tuple(row.values()): row for row in held}.values())
        self.session.run_each(
            f"DELETE FROM {stage} WHERE {self._is_key}", unique, step="leave the locked rows out"
        )
        self.session.conn.commit()
        return self.pending(events) if events else None


def _currency(row: Mapping[str, Any]) -> tuple[object, ...]:
    """Order a key's versions as ``ProtectionSql.current`` does; the largest is the current one."""
    written = row["ec_updated_at"]
    return (
        row["ec_active_flag"] == "Y",
        row["ec_delete_flag"] == "Y",
        written is not None,
        written,
        row["ec_row_id"],
    )


def guard_for(session: Session, task: SqlTask) -> StandardGuard | None:
    """Return the guard of a target with protected rows, refusing to replace them."""
    if not exists(session):
        return None
    if task.action == SqlAction.SETUP_TABLE:
        return None
    if task.action not in MERGES | {SqlAction.DELETE_ROWS}:
        refuse_replacement(session)
    if task.action == SqlAction.DELETE_ROWS:
        state = session.run(
            f"SELECT EC_PROTECTION AS protection FROM {session.relation} "
            "WHERE EC_PROTECTION IS NOT NULL",
            step="read protected writer contract",
        ).first()
        assert state is not None
        task = contract_task(session, task, state.protection)
    return StandardGuard(session, task)


def checked_controls(session: Session, stage: str, task: SqlTask, label: str) -> Blanks:
    """Refuse LOCK_LEVEL and BLANK_COLUMNS values the merge cannot follow exactly."""
    names = [name.lower() for name, _ in session.columns(stage)]
    if LOCK_LEVEL in names:
        levels = session.run(
            f"SELECT DISTINCT LOCK_LEVEL FROM {stage} WHERE LOCK_LEVEL IS NOT NULL",
            step="read the LOCK_LEVEL values",
        ).scalars()
        if wrong := sorted(set(map(str, levels)) - set(LockLevel)):
            raise wrong_level_error(label, wrong[0])
    if BLANK_COLUMNS not in names:
        return {}
    found = session.run(
        f"SELECT DISTINCT BLANK_COLUMNS FROM {stage} WHERE BLANK_COLUMNS IS NOT NULL",
        step="read the BLANK_COLUMNS values",
    ).scalars()
    blanks = named_blanks(task, label, names, map(str, found))
    named = {column for columns in blanks.values() for column in columns}
    required = session.not_null_columns(session.target)
    if fixed := sorted(named & required):
        raise SqlGuardError(
            f"{label}: NULL_VALUE: BLANK_COLUMNS names {', '.join(fixed)}, which the target "
            "declares NOT NULL; give it a value or remove it from BLANK_COLUMNS"
        )
    for column in sorted(named):
        clears, binds = _clearing(blanks, column)
        given = session.run(
            f"SELECT COUNT(*) FROM {stage} WHERE {column} IS NOT NULL AND {clears}",
            binds,
            step="cleared cells with a value",
        ).scalar_one()
        if given:
            raise cleared_value_error(label, int(given), column)
    return blanks


def _clearing(blanks: Blanks, column: str) -> tuple[str, dict[str, object]]:
    """Return the condition that a staged row clears ``column``, with its bound values."""
    values = [value for value, columns in blanks.items() if column in columns]
    binds: dict[str, object] = {f"etl_b_{column}_{i}": v for i, v in enumerate(values)}
    return f"BLANK_COLUMNS IN ({', '.join(f':{name}' for name in binds)})", binds


def fill_kept(session: Session, stage: str, task: SqlTask, blanks: Blanks) -> None:
    """Give the stage the target's value wherever the SELECT returns NULL and clears nothing."""
    keys = {key.lower() for key in task.merge_key}
    match = key_match(task.merge_key, "t", bare(stage))
    assignments: list[str] = []
    params: dict[str, object] = {}
    for name, _ in session.columns(stage):
        if name.lower() in keys or is_upload_control(name):
            continue
        empty = f"{name} IS NULL"
        if any(name.lower() in columns for columns in blanks.values()):
            clears, binds = _clearing(blanks, name.lower())
            params |= binds
            empty += f" AND (BLANK_COLUMNS IS NULL OR NOT {clears})"
        kept = f"(SELECT t.{name} FROM {session.relation} t WHERE {match})"
        assignments.append(f"{name} = CASE WHEN {empty} THEN {kept} ELSE {name} END")
    session.run(
        f"UPDATE {stage} SET {', '.join(assignments)} WHERE EXISTS "
        f"(SELECT 1 FROM {session.relation} t WHERE {match})",
        params,
        step="keep the target's values where the SELECT returns NULL",
    )
    session.conn.commit()
