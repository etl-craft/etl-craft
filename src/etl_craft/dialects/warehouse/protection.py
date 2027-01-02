"""In-row fingerprints and transient lock projections for a protected mutation."""

from dataclasses import dataclass


def blanked(column: str, text_type: str, alias: str = "s") -> str:
    """Whether the staged row names ``column`` in its ``BLANK_COLUMNS``."""
    names = f"REPLACE(LOWER(CAST({alias}.BLANK_COLUMNS AS {text_type})), ' ', '')"
    return f"POSITION('|{column.lower()}|' IN '|' || {names} || '|') > 0"


@dataclass(frozen=True)
class KeptValues:
    """How ``PRESERVE_TARGET`` fills a staged NULL from target row ``t``."""

    preserve: bool = False
    blank_type: str | None = None
    """The warehouse's text type when the stage has ``BLANK_COLUMNS``."""

    def value(self, column: str) -> str:
        """Return the value the merge writes for ``column``, before any lock."""
        if not self.preserve:
            return f"s.{column}"
        kept = f"COALESCE(s.{column}, t.{column})"
        if self.blank_type is None:
            return kept
        return f"CASE WHEN {blanked(column, self.blank_type)} THEN NULL ELSE {kept} END"

    def supplied(self, column: str) -> str:
        """Whether the staged row gives ``column`` a value or clears it."""
        given = f"s.{column} IS NOT NULL"
        if self.blank_type is None:
            return given
        return f"({given} OR COALESCE({blanked(column, self.blank_type)}, FALSE))"


def filled_stage(
    stage: str, target: str, columns: tuple[str, ...], keys: tuple[str, ...], kept: KeptValues
) -> str:
    """Read the stage with every kept value taken from the target; ``columns`` excludes hashes."""
    fixed = {key.lower() for key in keys} | {"lock_level", "blank_columns"}
    selection = ", ".join(
        f"s.{c}" if c.lower() in fixed else f"{kept.value(c)} AS {c}" for c in columns
    )
    match = " AND ".join(f"t.{key} = s.{key}" for key in keys)
    return f"SELECT {selection} FROM {stage} s LEFT JOIN {target} t ON {match}"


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
            f"SELECT COUNT(*) FROM {self.target} t WHERE EC_ROW_FINGERPRINT IS NULL OR "
            f"EC_ROW_FINGERPRINT IS DISTINCT FROM {self.row_hash}"
        )

    def current(self, where: str) -> str:
        """Use the latest physical version, including a deleted key awaiting revival.

        A key has at most one active version; without one, its latest is the version a soft
        delete closed. EC_ROW_ID names the writing task run, not when it wrote, so it only breaks
        a tie after the time of the last change. ``where`` selects keys over the target alias
        ``t`` before ranking, so the window covers only the keys being changed; it must read
        key columns alone, so every version of a key is kept or dropped together.
        """
        return (
            f"SELECT * FROM (SELECT t.*, ROW_NUMBER() OVER (PARTITION BY {self.key_hash} "
            "ORDER BY CASE WHEN t.EC_ACTIVE_FLAG = 'Y' THEN 0 WHEN t.EC_DELETE_FLAG = 'Y' THEN 1 "
            "ELSE 2 END, t.EC_UPDATED_AT DESC, t.EC_ROW_ID DESC) AS etl_rank "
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
        lock_level: bool,
        include_unchanged: bool,
    ) -> str:
        """Project mutation flags with one set-based join, including unchanged uploads."""
        cells = "".join(
            f",{hashed} AS cell_{i}" for i, hashed in enumerate(self.cell_hashes.values())
        )
        mutating = "p.EC_ROW_ID IS NULL"
        selected = "TRUE" if include_unchanged else mutating
        control = "t.LOCK_LEVEL" if lock_level else "NULL"
        return (
            f"SELECT DISTINCT {self.key_hash} AS key_hash,{control} AS lock_level{cells},"
            f"{mutating} AS mutating FROM {stage} t LEFT JOIN {self.target} p "
            f"ON {match} AND NOT ({changed}) WHERE {selected}"
        )

    def protect_stage(
        self, stage: str, columns: tuple[str, ...], *, delete: bool, kept: KeptValues | None = None
    ) -> str:
        """Exclude protected rows and overlay locked values before hashing the source."""
        key = self.key_hash.replace("t.", "s.")
        state = self.state()
        lock = f"EXISTS (SELECT 1 FROM ({state}) p WHERE p.key_hash = {key} AND p.locked"
        selection = ", ".join(f"s.{column}" for column in columns)
        kept = kept or KeptValues()
        if not delete:
            selection = ", ".join(
                f"s.{column}"
                if column.lower() in {"lock_level", "blank_columns"}
                else f"CASE WHEN {lock} AND p.column_name = '{column.lower()}') "
                f"THEN t.{column} ELSE {kept.value(column)} END AS {column}"
                for column in columns
            )
        join = (
            ""
            if delete
            else f" LEFT JOIN ({self.current(self.keys_in(stage))}) t ON {self.key_hash} = {key}"
        )
        row_lock = lock + (")" if delete else " AND p.column_name = '*')")
        return f"SELECT {selection} FROM {stage} s{join} WHERE NOT {row_lock}"

    def locked_rows(
        self, stage: str, columns: tuple[str, ...], text_type: str, kept: KeptValues
    ) -> str:
        """Read the staged rows a row lock keeps out, apart from unchanged input."""
        key = self.key_hash.replace("t.", "s.")
        listed = ", ".join(f"s.{column}" for column in columns)
        differs = " OR ".join(
            f"{kept.value(column)} IS DISTINCT FROM t.{column}"
            for column in self.cell_hashes
            if column in {name.lower() for name in columns}
        )
        return (
            f"SELECT {listed}, 'REJECT' AS etl_action, "
            "'ROW_LOCKED: row locked by ' || p.locked_by AS etl_reason, "
            f"CAST(NULL AS {text_type}) AS etl_column FROM {stage} s "
            f"JOIN ({self.current(self.keys_in(stage))}) t ON {self.key_hash} = {key} "
            f"JOIN ({self.state()}) p ON p.key_hash = {key} "
            f"WHERE p.locked AND p.column_name = '*' AND ({differs})"
        )

    def prevented(
        self, stage: str, columns: tuple[str, ...], *, delete: bool, kept: KeptValues | None = None
    ) -> str:
        """Count attempted changes to locked business ``columns``, apart from unchanged input."""
        key = self.key_hash.replace("t.", "s.")
        current = self.current(self.keys_in(stage))
        join = f"FROM {stage} s JOIN ({current}) t ON {self.key_hash} = {key} "
        state = self.state()
        kept = kept or KeptValues()
        if delete:
            return (
                f"SELECT DISTINCT {key} AS key_hash, p.column_name {join} "
                f"JOIN ({state}) p ON p.key_hash = {key} WHERE p.locked"
            )
        return " UNION ALL ".join(
            f"SELECT {key} AS key_hash, '{column.lower()}' AS column_name {join} "
            f"WHERE {kept.value(column)} IS DISTINCT FROM t.{column} AND EXISTS "
            f"(SELECT 1 FROM ({state}) p WHERE p.key_hash = {key} AND p.locked "
            f"AND p.column_name IN ('*', '{column.lower()}'))"
            for column in columns
        )

    def invalid_keys(self, keys: tuple[str, ...], *, scd2: bool) -> str:
        """Reject ambiguous current ownership and NULL business identities before activation."""
        nulls = " OR ".join(f"{key} IS NULL" for key in keys)
        active = "WHERE EC_ACTIVE_FLAG = 'Y'" if scd2 else ""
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
    return f"SELECT DISTINCT {hashed} AS key_hash FROM {target} t WHERE t.EC_PROTECTION IS NOT NULL"
