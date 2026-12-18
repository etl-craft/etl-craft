"""In-row fingerprints and transient lock projections for a protected mutation."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ProtectionSql:
    """Build row-state projections without persistent warehouse side tables."""

    target: str
    state_table: str
    key_hash: str
    cell_hashes: dict[str, str]
    row_hash: str

    def state(self) -> str:
        """Read the transient current-cell projection."""
        return f"SELECT * FROM {self.state_table}"

    def drift(self) -> str:
        """Find rows changed without their committed protection fingerprint."""
        return (
            f"SELECT COUNT(*) FROM {self.target} t WHERE ETL_ROW_FINGERPRINT IS NULL OR "
            f"ETL_ROW_FINGERPRINT IS DISTINCT FROM {self.row_hash}"
        )

    def current(self, where: str) -> str:
        """Use the latest physical version, including a deleted key awaiting revival.

        A key has at most one active version; without one, its latest is the version a soft
        delete closed. ROW_ID names the writing task run, not when it wrote, so it only breaks
        a tie after the time of the last change. ``where`` selects keys over the target alias
        ``t`` before ranking, so the window covers only the keys being changed; it must read
        key columns alone, so every version of a key is kept or dropped together.
        """
        return (
            f"SELECT * FROM (SELECT t.*, ROW_NUMBER() OVER (PARTITION BY {self.key_hash} "
            "ORDER BY CASE WHEN t.ACTIVE_FLAG = 'Y' THEN 0 WHEN t.DELETE_FLAG = 'Y' THEN 1 "
            "ELSE 2 END, t.UPDATE_DATE DESC, t.ROW_ID DESC) AS etl_rank "
            f"FROM {self.target} t WHERE {where}) v WHERE etl_rank = 1"
        )

    def keys_in(self, table: str, alias: str = "s", column: str = "") -> str:
        """Select target rows whose key is in ``table``, by its key hash ``column`` if named."""
        hashed = column or self.key_hash.replace("t.", f"{alias}.")
        return f"{self.key_hash} IN (SELECT {hashed} FROM {table} {alias})"

    def incoming(
        self,
        stage: str,
        match: str,
        changed: str,
        *,
        locked: bool,
        include_unchanged: bool,
    ) -> str:
        """Project mutation flags with one set-based join, including unchanged uploads."""
        cells = "".join(
            f",{hashed} AS cell_{i}" for i, hashed in enumerate(self.cell_hashes.values())
        )
        mutating = "p.ROW_ID IS NULL"
        selected = "TRUE" if include_unchanged else mutating
        control = "t.LOCKED" if locked else "NULL"
        return (
            f"SELECT DISTINCT {self.key_hash} AS key_hash,{control} AS upload_locked{cells},"
            f"{mutating} AS mutating FROM {stage} t LEFT JOIN {self.target} p "
            f"ON {match} AND NOT ({changed}) WHERE {selected}"
        )

    def protect_stage(
        self, stage: str, columns: tuple[str, ...], *, delete: bool, preserve: bool = False
    ) -> str:
        """Exclude protected rows and overlay locked values before hashing the source."""
        key = self.key_hash.replace("t.", "s.")
        state = self.state()
        lock = f"EXISTS (SELECT 1 FROM ({state}) p WHERE p.key_hash = {key} AND p.locked"
        selection = ", ".join(f"s.{column}" for column in columns)
        if not delete:
            selection = ", ".join(
                f"s.{column}"
                if column.lower() == "locked"
                else f"CASE WHEN {lock} AND p.column_name = '{column.lower()}') "
                f"THEN t.{column} ELSE "
                + (f"COALESCE(s.{column}, t.{column})" if preserve else f"s.{column}")
                + f" END AS {column}"
                for column in columns
            )
        join = (
            ""
            if delete
            else f" LEFT JOIN ({self.current(self.keys_in(stage))}) t ON {self.key_hash} = {key}"
        )
        row_lock = lock + (")" if delete else " AND p.column_name = '*')")
        return f"SELECT {selection} FROM {stage} s{join} WHERE NOT {row_lock}"

    def prevented(
        self, stage: str, columns: tuple[str, ...], *, delete: bool, preserve: bool = False
    ) -> str:
        """Count attempted changes to locked business ``columns``, apart from unchanged input."""
        key = self.key_hash.replace("t.", "s.")
        current = self.current(self.keys_in(stage))
        join = f"FROM {stage} s JOIN ({current}) t ON {self.key_hash} = {key} "
        state = self.state()
        if delete:
            return (
                f"SELECT DISTINCT {key} AS key_hash, p.column_name {join} "
                f"JOIN ({state}) p ON p.key_hash = {key} WHERE p.locked"
            )
        return " UNION ALL ".join(
            f"SELECT {key} AS key_hash, '{column.lower()}' AS column_name {join} "
            f"WHERE s.{column} IS DISTINCT FROM t.{column} AND EXISTS "
            f"(SELECT 1 FROM ({state}) p WHERE p.key_hash = {key} AND p.locked "
            f"AND p.column_name IN ('*', '{column.lower()}'))"
            for column in columns
        )

    def invalid_keys(self, keys: tuple[str, ...], *, scd2: bool) -> str:
        """Reject ambiguous current ownership and NULL business identities before activation."""
        nulls = " OR ".join(f"{key} IS NULL" for key in keys)
        active = "WHERE ACTIVE_FLAG = 'Y'" if scd2 else ""
        return (
            f"SELECT (SELECT COUNT(*) FROM {self.target} WHERE {nulls}) + "
            f"(SELECT COUNT(*) FROM (SELECT {', '.join(keys)} FROM {self.target} {active} "
            f"GROUP BY {', '.join(keys)} HAVING COUNT(*) > 1) d)"
        )


def bound_relation(columns: tuple[tuple[str, str], ...], count: int) -> str:
    """Project bounded metadata rows with explicit types on every provider."""
    return " UNION ALL ".join(
        "SELECT "
        + ", ".join(
            f"CAST(:v_{row}_{index} AS {kind}) AS {name}"
            for index, (name, kind) in enumerate(columns)
        )
        for row in range(count)
    )


def recovery_candidates(target: str, hashed: str) -> str:
    """Stream only protected key fingerprints through the warehouse cursor once."""
    return (
        f"SELECT DISTINCT {hashed} AS key_hash FROM {target} t WHERE t.ETL_PROTECTION IS NOT NULL"
    )
