"""Refuse stale helper identities and explain likely rename plans without changing them."""

import csv
import io
import re
from collections.abc import Mapping
from pathlib import Path

from sqlalchemy.engine import Connection

from etl_craft.config import ConnectorConfig
from etl_craft.core.enums_config import RenameKind
from etl_craft.core.errors import MetadataFileError
from etl_craft.core.text import is_metadata_code
from etl_craft.core.time import as_utc
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.config_rows import TABLES, TASKS, Key, StoredRow
from etl_craft.engine.repository.pipelines import current_project_id
from etl_craft.services.config_models import ConfigFiles, FileRow, RenameRow
from etl_craft.services.doctor import Status
from etl_craft.services.validate import Finding

RENAMES_FILE = "renames.csv"
RENAME_COLUMNS = ("OBJECT_KIND", "PIPELINE_CODE", "OLD_CODE", "NEW_CODE", "REASON")
# Free text may mention an old code; only code-bearing columns must move to the new one.
_PROSE = frozenset(
    {"DESCRIPTION", "REASON", "PIPELINE_NAME", "TASK_NAME", "ALERT_SUBJECT", "ALERT_BODY"}
)


def read_renames(path: Path, payload: bytes, problems: list[str]) -> tuple[RenameRow, ...]:
    """Parse ``renames.csv`` in file order, adding each malformed row to ``problems``."""
    try:
        content = payload.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        problems.append(f"{path} is not UTF-8 text: {error}")
        return ()
    reader = csv.reader(io.StringIO(content, newline=""))
    header = next(reader, None)
    if header is None or tuple(name.strip() for name in header) != RENAME_COLUMNS:
        problems.append(
            f"{path} line 1: header {header!r}; expected {','.join(RENAME_COLUMNS)}; "
            "write exactly that header"
        )
        return ()
    rows: list[RenameRow] = []
    for cells in reader:
        line = reader.line_num
        if not any(cell.strip() for cell in cells):
            continue
        if len(cells) != len(RENAME_COLUMNS):
            problems.append(
                f"{path} line {line}: {len(cells)} values for {len(RENAME_COLUMNS)} columns; "
                "quote a value that holds a comma"
            )
            continue
        row = _rename_row(path, line, [cell.strip() for cell in cells], problems)
        if row is not None:
            rows.append(row)
    _check_order(path, rows, problems)
    return tuple(rows)


def _rename_row(path: Path, line: int, cells: list[str], problems: list[str]) -> RenameRow | None:
    kind, pipeline, old, new, reason = cells
    where = f"{path} line {line}"
    if kind not in RenameKind.__members__:
        problems.append(f"{where}, column OBJECT_KIND: {kind!r}; expected PIPELINE or TASK")
        return None
    for column, value in (("PIPELINE_CODE", pipeline), ("OLD_CODE", old), ("NEW_CODE", new)):
        if not is_metadata_code(value):
            problems.append(
                f"{where}, column {column}: {value!r}; expected a letter followed by letters, "
                "digits or underscores, at most 128 characters"
            )
            return None
    if not reason:
        problems.append(f"{where}, column REASON: empty; expected why the code changes")
        return None
    if old == new:
        problems.append(f"{where}: OLD_CODE equals NEW_CODE {old!r}; remove the row")
        return None
    if kind == RenameKind.PIPELINE and pipeline != new:
        problems.append(
            f"{where}, column PIPELINE_CODE: {pipeline!r}; expected the pipeline's new code "
            f"{new!r} on a PIPELINE row"
        )
        return None
    return RenameRow(line, RenameKind(kind), pipeline, old, new, reason)


def _check_order(path: Path, rows: list[RenameRow], problems: list[str]) -> None:
    """Refuse duplicates, cycles and task rows naming a pipeline's code from before its rename."""
    renamed_pipelines = {row.old_code: row for row in rows if row.kind == RenameKind.PIPELINE}
    seen: dict[tuple[str, str, str], RenameRow] = {}
    targets: dict[tuple[str, str, str], RenameRow] = {}
    for row in rows:
        scope = "" if row.kind == RenameKind.PIPELINE else row.pipeline_code
        source, target = (row.kind, scope, row.old_code), (row.kind, scope, row.new_code)
        for index, other in ((seen, source), (targets, target)):
            if other in index:
                first = index[other]
                problems.append(
                    f"{path} lines {first.line} and {row.line} both rename {row.kind} "
                    f"{other[2]!r}; keep one row per object"
                )
        if source in targets and targets[source].old_code == row.new_code:
            problems.append(
                f"{path} lines {targets[source].line} and {row.line}: {row.old_code!r} and "
                f"{row.new_code!r} rename into each other; expected one final code; remove "
                "the cycle"
            )
        seen.setdefault(source, row)
        targets.setdefault(target, row)
        earlier = renamed_pipelines.get(row.pipeline_code)
        if row.kind == RenameKind.TASK and earlier is not None:
            problems.append(
                f"{path} line {row.line}, column PIPELINE_CODE: {row.pipeline_code!r} is renamed "
                f"to {earlier.new_code!r} on line {earlier.line}; name the pipeline's final code"
            )


def stale_references(files: ConfigFiles) -> list[str]:
    """Name each config cell still holding a code that ``renames.csv`` renames away."""
    problems = []
    for rename in files.renames:
        token = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(rename.old_code) + r"(?![A-Za-z0-9_])")
        qualified = f"{rename.pipeline_code}.{rename.old_code}"
        for file, rows in files.rows.items():
            for row in rows.values():
                pipeline = row.values.get("PIPELINE_CODE")
                for column, value in row.values.items():
                    if column in _PROSE or not isinstance(value, str):
                        continue
                    if rename.kind == RenameKind.PIPELINE and column.endswith("TASK_CODE"):
                        continue
                    if rename.kind == RenameKind.PIPELINE or pipeline == rename.pipeline_code:
                        stale = bool(token.search(value))
                    else:
                        stale = qualified in value
                    if stale:
                        problems.append(
                            f"{files.directory / file} line {row.line}, column {column}: "
                            f"{value!r} still names {rename.kind} {rename.old_code!r}, which "
                            f"{RENAMES_FILE} line {rename.line} renames to "
                            f"{rename.new_code!r}; write the new code"
                        )
    return problems


def mentioned_files(config: ConnectorConfig, code: str) -> tuple[str, ...]:
    """List project helper files still naming an old code, including JSON parameters."""
    found = []
    token = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(code) + r"(?![A-Za-z0-9_])")
    for table in TABLES:
        path = config.project_dir / "config" / table.file
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as error:
            raise MetadataFileError(
                f"{path}: cannot inspect old-code references ({error}); expected a readable "
                "UTF-8 config file; correct its encoding or permissions before renaming"
            ) from error
        if token.search(content):
            found.append(str(path))
    return tuple(found)


def refuse_stale_codes(
    conn: Connection, files: ConfigFiles, current: Mapping[str, Mapping[Key, StoredRow]]
) -> None:
    """Reserve renamed-away insert keys using typed metadata history, never a second store."""
    for rename in conn.execute(
        statement(conn, "renamed_codes"), {"project_id": current_project_id()}
    ):
        key = (
            (rename.old_code,)
            if rename.file == "pipelines.csv"
            else (rename.pipeline_code, rename.old_code)
        )
        row = files.rows.get(rename.file, {}).get(key)
        if row is not None and key not in current[rename.file]:
            raise MetadataFileError(
                f"{files.directory / rename.file} line {row.line}: code {rename.old_code!r} "
                f"was renamed to {rename.new_code!r} by {rename.actor!r} "
                f"at {as_utc(rename.renamed_at)}; "
                "expected the renamed identity, not a new row under its old code; "
                "update the file, or use a different code"
            )


def likely_renames(
    files: ConfigFiles,
    current: Mapping[str, Mapping[Key, StoredRow]],
    final: Mapping[str, Mapping[Key, FileRow]],
) -> tuple[Finding, ...]:
    """Warn on explicit retire/insert pairs with identical task and parameter definitions."""
    findings = []
    submitted = files.rows.get(TASKS.file, {})
    for old_key, retired in submitted.items():
        existing = current[TASKS.file].get(old_key)
        if retired.active or existing is None or not existing.active:
            continue
        old_definition = _definition(existing.values, old_key, final, current)
        for new_key, inserted in submitted.items():
            if (
                inserted.active
                and new_key not in current[TASKS.file]
                and old_key[0] == new_key[0]
                and old_definition == _definition(inserted.values, new_key, final, current)
            ):
                findings.append(
                    Finding(
                        f"{files.directory / TASKS.file} line {inserted.line}",
                        Status.WARN,
                        f"likely rename {old_key[0]}.{old_key[1]} to {new_key[1]}: the same "
                        "task definition is retired and inserted; preserve offsets and consumed "
                        f"events by adding `TASK,{old_key[0]},{old_key[1]},{new_key[1]},REASON` "
                        f"to config/{RENAMES_FILE}, or with `etl-craft rename --pipeline "
                        f"{old_key[0]} --task {old_key[1]} --to {new_key[1]} --reason REASON`",
                    )
                )
    return tuple(findings)


def _definition(
    values: Mapping[str, object],
    key: Key,
    final: Mapping[str, Mapping[Key, FileRow]],
    current: Mapping[str, Mapping[Key, StoredRow]],
) -> tuple[dict[str, object], dict[object, object]]:
    parameters: dict[object, object] = {
        k[2]: r.values["PARAMETER_VALUE"]
        for k, r in current["task_parameters.csv"].items()
        if k[:2] == key and r.active
    }
    parameters.update(
        {
            k[2]: r.values["PARAMETER_VALUE"]
            for k, r in final["task_parameters.csv"].items()
            if k[:2] == key and r.active
        }
    )
    return ({name: values[name] for name in TASKS.updated}, parameters)
