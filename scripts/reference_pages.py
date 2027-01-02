"""Render reference pages from the package's configuration, schemas and action contracts.

``docs/gen_reference_pages.py`` writes these pages into the documentation build.
"""

from __future__ import annotations

import ast
import csv
import re
from dataclasses import MISSING, Field, dataclass, field, fields, is_dataclass
from enum import Enum
from importlib import import_module
from importlib.machinery import SourceFileLoader
from importlib.util import find_spec
from inspect import getdoc, getsource
from io import StringIO
from pathlib import Path
from pkgutil import walk_packages
from textwrap import dedent
from types import UnionType
from typing import ClassVar, Literal, Union, get_args, get_origin, get_type_hints

import etl_craft
from etl_craft.cli.commands.migrate import MigrationResult
from etl_craft.config.loader import settings_by_section
from etl_craft.core.enums import ActionName, Handler
from etl_craft.core.enums_load_rules import SCREENED
from etl_craft.core.errors import ConfigurationError
from etl_craft.core.task_parameter_specs import (
    COMMON_PARAMETER_NAMES,
    SPEC_BY_NAME,
    format_default,
    handler_parameter_names,
    parameter_metadata,
)
from etl_craft.dialects.warehouse.base import STORAGE_PARAMETERS
from etl_craft.handlers import alert_message
from etl_craft.handlers.sql.spec import FLAGS
from etl_craft.services.catalog import document as catalog_document
from etl_craft.services.operations.action_types import Action
from etl_craft.services.operations.actions import ACTIONS
from etl_craft.services.operations.requests import NoInput

REPO = Path(__file__).resolve().parents[1]
ANNOTATED = REPO / "docs" / "craft-connector.example.yml"
EXAMPLES = REPO / "docs" / "examples"
SCHEMA = REPO / "src" / "etl_craft" / "dialects" / "engine" / "postgres" / "schema.sql"
HANDLER_GUIDES = {
    "Every task": "../guides/pipelines-and-tasks.md#cfg_task_parameters",
    "SQL": "../guides/sql-tasks.md",
    "PYTHON": "../guides/python-scripts.md",
    "FILE_VALIDATION": "../guides/stewardship.md",
    "SQL_SCRIPT": "../guides/sql-scripts.md",
    "BUSINESS_RULES": "../guides/business-rules.md",
    "ALERT": "../guides/alerts.md",
    "EVENT_WAIT": "../guides/event-waits.md",
    "RUN_PIPELINE": "../guides/pipeline-triggers.md",
}


def written_in(key: str, text: str) -> bool:
    """Whether ``text`` (a YAML file) sets ``key``, or shows it commented out."""
    return re.search(rf"(^|\s|#\s*){re.escape(key)}:", text, re.MULTILINE) is not None


def setting_sources(key: str) -> list[str]:
    """Return the annotated reference, or else the examples, that show ``key``."""
    if written_in(key, ANNOTATED.read_text(encoding="utf-8")):
        return [ANNOTATED.name]
    return sorted(
        path.name for path in EXAMPLES.glob("*.yml") if written_in(key, path.read_text("utf-8"))
    )


def configuration_page() -> str:
    """Return the configuration reference: every setting, by section, and where it is shown."""
    lines = [
        "# craft-connector.yml",
        "",
        "Every setting the loader accepts, by section, generated from the loader itself. A key "
        "it does not accept stops every command with the key named. Each setting is explained "
        "where it is shown: the [annotated reference](../craft-connector.example.yml), or the "
        "[example](../examples/README.md) that uses it.",
        "",
        "`Orchestration` settings, and each section's `Profile`, may be written at the section "
        "level or in a profile block (`dev:`, `prod:`, ...); `Engine` and `Warehouse` "
        "connection fields are written in a profile block.",
        "",
        "If `Secrets.Profile` names a variable, set it to one of your defined profiles. "
        "Unsetting it or setting it to an empty value refuses startup.",
        "",
        "`Artifacts` and `Logs` can use flat settings or environment blocks selected by "
        "`Secrets.Profile`. `Object_store` names an `Object_stores` entry "
        "for S3. If the section has blocks, it must include the selected environment.",
        "",
    ]
    for section, keys in settings_by_section().items():
        lines += [f"## `{section}`", "", "| Setting | Shown in |", "|---|---|"]
        for key in sorted(keys, key=str.lower):
            shown = ", ".join(
                f"[`{name}`](../{'examples/' if name != ANNOTATED.name else ''}{name})"
                for name in setting_sources(key)
            )
            lines.append(f"| `{key}` | {shown} |")
        lines.append("")
    return "\n".join(lines)


def handler_parameters() -> dict[str, list[tuple[str, str]]]:
    """Return each handler's parameters from the registry, with what each applies to."""
    sql = []
    for name in sorted(handler_parameter_names(Handler.SQL)):
        if name in FLAGS:
            applies = ", ".join(f"`{action}`" for action in sorted(FLAGS[name]))
        elif name == "REJECT_LIMIT":
            applies = ", ".join(f"`{action}`" for action in sorted(SCREENED))
        elif name in STORAGE_PARAMETERS:
            applies = "where the table's files live"
        else:
            applies = ""
        sql.append((name, applies))
    alert = [
        (name, "EMAIL channels" if name in alert_message.EMAIL_PARAMETERS else "")
        for name in sorted(handler_parameter_names(Handler.ALERT))
    ]
    return {
        "Every task": [(name, "") for name in sorted(COMMON_PARAMETER_NAMES)],
        "SQL": sql,
        "SQL_SCRIPT": [(name, "") for name in sorted(handler_parameter_names(Handler.SQL_SCRIPT))],
        "PYTHON": [(name, "") for name in sorted(handler_parameter_names(Handler.PYTHON))],
        "FILE_VALIDATION": [
            (name, "") for name in sorted(handler_parameter_names(Handler.FILE_VALIDATION))
        ],
        "BUSINESS_RULES": [
            (name, "") for name in sorted(handler_parameter_names(Handler.BUSINESS_RULES))
        ],
        "ALERT": alert,
        "EVENT_WAIT": [
            (name, "local mode") for name in sorted(handler_parameter_names(Handler.EVENT_WAIT))
        ],
        "RUN_PIPELINE": [
            (name, "") for name in sorted(handler_parameter_names(Handler.RUN_PIPELINE))
        ],
    }


def task_parameters_page() -> str:
    """Return the task parameter reference generated from the typed parameter registry."""
    lines = [
        "# Task parameters",
        "",
        "Every `CFG_TASK_PARAMETERS.PARAMETER_NAME` etl-craft reads, by handler, generated from "
        "the typed task-parameter registry (`core/task_parameter_specs.py`). Each is explained in "
        "its handler's guide. A `BUSINESS_RULES` task's rules are rows of `CFG_BUSINESS_RULES`, "
        "not parameters. An unknown parameter name is refused by "
        "[`validate`](../guides/validating.md) and `deploy` with the closest valid name.",
        "",
    ]
    for handler_key, params in handler_parameters().items():
        resolved = None if handler_key == "Every task" else Handler(handler_key)
        title = handler_key if handler_key == "Every task" else f"`{handler_key}`"
        lines += [
            f"## {title}",
            "",
            f"Explained in [its guide]({HANDLER_GUIDES[handler_key]}).",
            "",
            "| Parameter | Type | Default | Allowed | Applies to | Description |",
            "|---|---|---|---|---|---|",
        ]
        for name, applies in params:
            kind, default, allowed, desc = parameter_metadata(name, resolved, markdown=True)
            lines.append(f"| `{name}` | {kind} | {default} | {allowed} | {applies} | {desc} |")
        lines.append("")
    return "\n".join(lines)


_DEFAULT_CLAIM = re.compile(
    r"`(?P<name>[A-Z][A-Z0-9_]+)`[^.\n]{0,60}?defaults?\s+to\s+`(?P<value>[^`]+)`",
    re.IGNORECASE,
)


def guide_drift_problems(guide_text: str, handler: Handler | None = None) -> list[str]:
    """Return every default claim in ``guide_text`` that disagrees with the parameter registry."""
    problems: list[str] = []
    for match in _DEFAULT_CLAIM.finditer(guide_text):
        name = match.group("name")
        claimed = match.group("value").strip()
        spec = SPEC_BY_NAME.get(name)
        if spec is None:
            continue
        expected = format_default(spec, handler)
        if not expected:
            continue
        if claimed.lower() not in expected.lower():
            problems.append(f"{name}: guide says default `{claimed}`, registry says `{expected}`")
    return problems


@dataclass
class Column:
    """One column of an Engine DB table."""

    name: str
    type: str
    nullable: bool = True
    default: str | None = None
    allowed: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Link:
    """One foreign key: the columns of a table that name a row of ``parent``."""

    columns: tuple[str, ...]
    parent: str
    parent_columns: tuple[str, ...]


@dataclass
class Table:
    """One Engine DB table, the comment above it, its columns, keys and links."""

    name: str
    comment: str
    columns: list[Column] = field(default_factory=list)
    primary: tuple[str, ...] = ()
    unique: list[str] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)

    @property
    def summary(self) -> str:
        """Return the comment's first sentence."""
        return re.split(r"(?<=\.)\s", self.comment, maxsplit=1)[0]

    def parents(self, column: str) -> list[tuple[str, str]]:
        """Return each table and column that ``column`` links to."""
        return [
            (link.parent, link.parent_columns[link.columns.index(column)])
            for link in self.links
            if column in link.columns
        ]


_CREATE = re.compile(r"CREATE TABLE (\w+) \((.*?)\n\);", re.DOTALL)
_CHECK_IN = re.compile(r"CHECK \((\w+) IN \(([^)]*)\)\)")
_UNIQUE_INDEX = re.compile(r"CREATE UNIQUE INDEX \w+\s+ON (\w+) \(([^)]*)\)(?:\s+WHERE ([^;]+))?;")
_REFERENCES = re.compile(r"(?:FOREIGN KEY \(([^)]*)\) )?REFERENCES (\w+) ?\(([^)]*)\)")
_ADDED_KEY = re.compile(r"ALTER TABLE (\w+) ADD\s+(FOREIGN KEY[^;]*);")
_PRIMARY = re.compile(r"PRIMARY KEY \(([^)]*)\)")
_NOT_A_COLUMN = {"CONSTRAINT", "CHECK", "PRIMARY", "FOREIGN", "UNIQUE"}


def definitions(body: str) -> list[str]:
    """Split a ``CREATE TABLE`` body into its column and constraint definitions, one line each."""
    found, depth, quoted = [""], 0, False
    for char in re.sub(r"--.*", "", body):
        quoted ^= char == "'"
        if not quoted:
            depth += (char == "(") - (char == ")")
            if char == "," and not depth:
                found.append("")
                continue
        found[-1] += char
    return [" ".join(definition.split()) for definition in found]


def split_names(text: str) -> tuple[str, ...]:
    """Return the names in a comma-separated list."""
    return tuple(name.strip() for name in text.split(","))


def read_link(definition: str) -> Link | None:
    """Return the foreign key a column or constraint definition declares, if any."""
    match = _REFERENCES.search(definition)
    if match is None:
        return None
    columns = split_names(match[1]) if match[1] else (definition.split()[0],)
    return Link(columns, match[2], split_names(match[3]))


def read_column(definition: str) -> Column:
    """Read one column definition."""
    name, rest = definition.split(None, 1)
    type_ = re.split(
        r"\s+(NOT NULL|DEFAULT|REFERENCES|GENERATED|PRIMARY|CONSTRAINT|CHECK|UNIQUE)\b", rest
    )[0]
    default = re.search(r"DEFAULT (.+?)(?= REFERENCES| CONSTRAINT| CHECK| NOT NULL|$)", rest)
    return Column(
        name,
        type_,
        nullable="NOT NULL" not in rest and "PRIMARY KEY" not in rest,
        default=default[1] if default else None,
    )


def schema_tables(schema: Path = SCHEMA) -> list[Table]:
    """Read the tables of ``schema``: comments, columns, allowed values, keys and links."""
    text = schema.read_text(encoding="utf-8")
    tables: list[Table] = []
    for match in _CREATE.finditer(text):
        before = text[: match.start()].rstrip("\n").split("\n")
        comment: list[str] = []
        while before and before[-1].startswith("--"):
            comment.insert(0, before.pop()[2:].strip())
        table = Table(match.group(1), " ".join(comment))
        for definition in definitions(match.group(2)):
            if definition.split()[0] not in _NOT_A_COLUMN:
                table.columns.append(read_column(definition))
                if "PRIMARY KEY" in definition:
                    table.primary = (table.columns[-1].name,)
            elif primary := _PRIMARY.search(definition):
                table.primary = split_names(primary[1])
            if link := read_link(definition):
                table.links.append(link)
        for column, values in _CHECK_IN.findall(match.group(2)):
            for col in table.columns:
                if col.name == column:
                    col.allowed = [v.strip().strip("'") for v in values.split(",")]
        tables.append(table)
    by_name = {table.name: table for table in tables}
    for table_name, column in re.findall(r"ALTER TABLE (\w+) DROP COLUMN (\w+);", text):
        if table_name in by_name:
            table = by_name[table_name]
            table.columns = [value for value in table.columns if value.name != column]
    for name, definition in _ADDED_KEY.findall(text):
        if link := read_link(" ".join(definition.split())):
            by_name[name].links.append(link)
    for name, columns, where in _UNIQUE_INDEX.findall(text):
        if name in by_name:
            key = ", ".join(c.strip() for c in columns.split(","))
            by_name[name].unique.append(key + (f" where {where.strip()}" if where else ""))
    return tables


# Every table except the AUD_CFG_ history tables, in the area whose diagram draws it.
SCHEMA_AREAS: dict[str, tuple[str, ...]] = {
    "Projects, pipelines and tasks": (
        "CFG_PROJECTS",
        "CFG_POOLS",
        "CFG_CALENDARS",
        "CFG_CALENDAR_HOLIDAYS",
        "CFG_PIPELINES",
        "CFG_PIPELINE_DEPENDENCIES",
        "CFG_TASKS",
        "CFG_TASK_DEPENDENCIES",
        "CFG_TASK_PARAMETERS",
    ),
    "Tables and rules": (
        "CFG_TABLES",
        "CFG_COLUMNS",
        "CFG_LOAD_RULES",
        "CFG_BUSINESS_RULES",
        "AUD_LOAD_RULE_COUNTS",
        "AUD_BUSINESS_RULE_RUNS",
        "AUD_BUSINESS_RULE_FLAGS",
    ),
    "People and access": (
        "CFG_ACCOUNTS",
        "CFG_API_TOKENS",
        "CFG_GROUPS",
        "CFG_GROUP_MEMBERS",
        "CFG_ROLES",
        "CFG_ROLE_ACTIONS",
        "CFG_ACCESS_GRANTS",
        "AUD_ACTIONS",
    ),
    "Runs": (
        "AUD_PIPELINE_RUNS",
        "AUD_TASK_RUNS",
        "AUD_TASK_ATTEMPTS",
        "AUD_GATE_DECISIONS",
        "AUD_CONSUMED_RUNS",
        "AUD_RUN_PARAMETER_OVERRIDES",
        "AUD_TASK_ITEMS",
    ),
    "Operator controls": (
        "AUD_PAUSES",
        "AUD_RUN_INTERVENTIONS",
        "AUD_CONTROL_REQUESTS",
        "AUD_ATTEMPT_END_CHECKS",
    ),
    "Events": (
        "AUD_TASK_EVENTS",
        "AUD_CONSUMED_FILES",
        "AUD_EVENT_FILE_DECISIONS",
        "AUD_CONSUMED_KEYS",
    ),
    "Alerts and announcements": (
        "CFG_ALERT_CHANNELS",
        "AUD_ALERT_DELIVERIES",
        "AUD_ANNOUNCEMENTS",
    ),
    "Uploads, seeds and protected rows": (
        "AUD_UPLOADS",
        "AUD_SEED_LOADS",
        "AUD_PROTECTION_EVENTS",
        "AUD_ERASURE_SUBJECTS",
    ),
    "Versions, lineage and documentation": (
        "AUD_PROJECT_BUNDLES",
        "AUD_PIPELINE_REPARSES",
        "AUD_MIGRATIONS",
        "AUD_LINEAGE_VERSIONS",
        "AUD_LINEAGE_VERSION_EDGES",
        "SYS_LINEAGE_CACHE",
        "AUD_TASK_DOCUMENTATION_VERSIONS",
        "AUD_DOCS_PUBLICATIONS",
    ),
    "Controllers and agents": (
        "SYS_CONTROLLERS",
        "SYS_AGENTS",
        "AUD_AGENT_COMMANDS",
        "SYS_AGENT_REQUEST_RECEIPTS",
        "SYS_CONNECTION_RESERVATIONS",
        "SYS_ATTEMPT_LOG_CHUNKS",
    ),
    "Engine state": (
        "SYS_TARGETS",
        "SYS_RESOURCE_LOCKS",
        "SYS_GATE_WAITS",
        "SYS_SCHEDULE_CURSORS",
        "SYS_TASK_OFFSETS",
        "SYS_HELD_POSITIONS",
        "SYS_TEAM_TABLES",
        "SYS_ENGINE_IDENTITY",
        "AUD_SCRATCH_LEFTOVERS",
    ),
    "Clean-up and copies": (
        "SYS_LAST_PURGES",
        "SYS_PENDING_ARCHIVES",
        "SYS_PENDING_LOG_DELETIONS",
        "SYS_CLONE_TABLES",
        "SYS_CLONE_CHANGES",
    ),
}


def schema_diagram(area: str, tables: list[Table]) -> list[str]:
    """Draw the ``tables`` of ``area`` with their key columns and every link they have."""
    # At full size, in a box that scrolls: shrunk to the page's width, a large area is unreadable.
    settings = ["---", "config:", "  er:", "    useMaxWidth: false", "---"]
    lines = [
        f'<div class="schema-diagram" markdown role="region" tabindex="0" '
        f'aria-label="Diagram: {area}">',
        "",
    ]
    lines += ["```mermaid", *settings, "erDiagram"]
    links = []
    for table in tables:
        linked = {column for link in table.links for column in link.columns}
        lines.append(f"    {table.name} {{")
        for column in table.columns:
            keys = [
                mark
                for mark, names in (("PK", table.primary), ("FK", linked))
                if column.name in names
            ]
            if keys:
                type_ = re.sub(r"\W.*", "", column.type)
                lines.append(f"        {type_} {column.name} {', '.join(keys)}")
        lines.append("    }")
        optional = {column.name for column in table.columns if column.nullable}
        for link in table.links:
            one = "|o" if optional & set(link.columns) else "||"
            label = ", ".join(link.columns)
            links.append(f'    {link.parent} {one}--o{{ {table.name} : "{label}"')
    return [*lines, *links, "```", "", "</div>", ""]


def schema_table_section(table: Table) -> list[str]:
    """Describe one table: its comment, columns and unique keys."""
    lines = [f"### `{table.name}`", "", table.comment, ""]
    lines += [
        "| Column | Type | Null | Default | Allowed values | Refers to |",
        "|---|---|---|---|---|---|",
    ]
    for col in table.columns:
        default = col.default.replace("|", r"\|") if col.default else None
        parents = ", ".join(f"[`{name}`](#{name.lower()})" for name, _ in table.parents(col.name))
        lines.append(
            f"| `{col.name}` | `{col.type}` | {'yes' if col.nullable else 'no'} | "
            f"{f'`{default}`' if default else ''} | "
            f"{', '.join(f'`{v}`' for v in col.allowed)} | {parents} |"
        )
    if table.primary:
        lines += ["", f"Primary key: `{', '.join(table.primary)}`."]
    if table.unique:
        lines += ["", "Unique: " + "; ".join(f"`{key}`" for key in table.unique) + "."]
    return [*lines, ""]


def schema_page() -> str:
    """Return the Engine DB schema reference: diagrams, then every table and column."""
    tables = {table.name: table for table in schema_tables()}
    lines = [
        "# Engine DB schema",
        "",
        "<style>.schema-diagram { overflow-x: auto; } "
        ".md-typeset table code { white-space: nowrap; } "
        ".md-typeset table:not([class]) th { min-width: 0; }</style>",
        "",
        "Every table and column of the Engine DB, generated from the PostgreSQL schema etl-craft "
        "creates; the SQLite schema has the same tables and columns, in the same order, with "
        "SQLite's types. [Download the list as a CSV file](engine-db-schema.csv): one row per "
        "column, ready to open in Excel.",
        "",
        "Your team fills the `CFG_` tables through the config files and the admin commands; "
        "etl-craft writes everything else. See [Pipelines and tasks]"
        "(../guides/pipelines-and-tasks.md) and [The Engine DB](../connectors/engine-db.md). "
        "The columns etl-craft adds to your warehouse tables are under [The columns the engine "
        "adds](../guides/sql-tasks.md#the-columns-the-engine-adds).",
        "",
        "## How to read the names",
        "",
        "| Name | Means |",
        "|---|---|",
        "| `CFG_…` | what people set |",
        "| `AUD_…` | what happened |",
        "| `SYS_…` | what the engine needs to work |",
        "| `AUD_CFG_…_HISTORY` | every version of each row of that `CFG_` table |",
        "| `…_AT` | a moment in time |",
        "| `…_DATE` | a day |",
        "| `…_FLAG` | `Y` or `N` |",
        "| `…_TYPE` | one of a fixed set of categories |",
        "| `…_BY`, `…_BY_TYPE` | who did it, and what kind of account that was |",
        "",
        "In the diagrams, each table shows its key columns only: `PK` is its primary key and `FK` "
        "a link to another table. A line goes from one row to the many rows that name it, and "
        "carries the linking column. A table without columns is drawn in full in another area. "
        "Scroll a wide diagram sideways.",
        "",
    ]
    for area, names in SCHEMA_AREAS.items():
        lines += [f"## {area}", "", "| Table | What it holds |", "|---|---|"]
        lines += [f"| [`{name}`](#{name.lower()}) | {tables[name].summary} |" for name in names]
        lines += ["", *schema_diagram(area, [tables[name] for name in names])]
    lines += ["## Every table", ""]
    for table in tables.values():
        lines += schema_table_section(table)
    return "\n".join(lines)


def schema_csv() -> str:
    """Return the same list as CSV: one row per column of every table."""
    area_of = {name: area for area, names in SCHEMA_AREAS.items() for name in names}
    out = StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(
        [
            "AREA",
            "TABLE_NAME",
            "WHAT_IT_HOLDS",
            "POSITION",
            "COLUMN_NAME",
            "TYPE",
            "PRIMARY_KEY_FLAG",
            "NULLABLE_FLAG",
            "DEFAULT_VALUE",
            "ALLOWED_VALUES",
            "REFERS_TO",
        ]
    )
    for table in schema_tables():
        for position, col in enumerate(table.columns, 1):
            writer.writerow(
                [
                    area_of.get(table.name, "History of CFG_ tables"),
                    table.name,
                    table.summary,
                    position,
                    col.name,
                    col.type,
                    "Y" if col.name in table.primary else "N",
                    "Y" if col.nullable else "N",
                    col.default or "",
                    ", ".join(col.allowed),
                    ", ".join(map(".".join, table.parents(col.name))),
                ]
            )
    return out.getvalue()


def actions_page() -> str:
    """Render each action's command, route, scope, role, audit and placement from its row."""
    from etl_craft.cli.commands import COMMANDS
    from etl_craft.core.enums import Audit, Placement
    from etl_craft.services.operations.actions import action_path

    commands: dict[str, list[str]] = {}
    for command in COMMANDS:
        for name in command.actions:
            commands.setdefault(name, []).append(f"`{command.name}`")
    lines = [
        "# Actions",
        "",
        "Every action has one row in `etl_craft.services.operations.actions`. The CLI and the",
        "HTTP API reach it through `invoke`, which checks the role and records the request; this",
        "page is generated from that table.",
        "",
        "| Action | Command | HTTP route | Scope | Role | Audited | Runs |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, action in sorted(ACTIONS.items()):
        route = f"`{action.method} {action_path(action)}`" if action.path else "—"
        audited = {Audit.NONE: "no", Audit.REQUEST: "yes", Audit.BY_ACTION: "yes, by the action"}
        where = "anywhere" if action.placement == Placement.ANYWHERE else "controller's host"
        lines.append(
            f'| <a id="action-{action_anchor(name)}"></a>[`{name}`](#{action_anchor(name)}) | '
            f"{', '.join(commands.get(name, [])) or '—'} | {route} | "
            f"{action.scope} | {action.role or 'none'} | {audited[action.audit]} | {where} |"
        )
    lines += ["", "## Requests and responses", ""]
    documents = document_classes()
    for name, action in sorted(ACTIONS.items()):
        lines += action_details(name, action, documents)
    return "\n".join(lines)


# The CLI wraps the operation's migration list in cli/commands/migrate.py.
HOST_JSON = {ActionName.MIGRATE: MigrationResult}
NON_DOCUMENT_IDENTIFIERS: frozenset[str] = frozenset()
OTHER_DOCUMENTS = {
    "etl-craft/alert/1": (
        "The outbound webhook payload is produced by `services.operations.alert_delivery`. "
        "See [Webhook JSON and signature](../guides/alerts.md#webhook-json-and-signature)."
    ),
    "etl-craft/bundle-manifest/1": (
        "The stored manifest is produced by `services.operations.bundles.publish`. "
        "See [Project bundles](../deploying/project-bundles.md)."
    ),
    catalog_document.SCHEMA: "See [Catalog document shape 2](catalog-document.md).",
}


def document_classes() -> dict[str, type]:
    """Discover schema-bearing dataclasses in their defining modules."""
    documents: dict[str, type] = {}
    for module in walk_packages(etl_craft.__path__, "etl_craft."):
        # Docs-only builds omit warehouse extras, so inspect source before importing candidates.
        spec = find_spec(module.name)
        if spec is None or not isinstance(spec.loader, SourceFileLoader):
            continue
        source = spec.loader.get_source(module.name) or ""
        if not re.search(r"^\s+SCHEMA\s*:", source, re.MULTILINE):
            continue
        for cls in vars(import_module(module.name)).values():
            if not isinstance(cls, type) or cls.__module__ != module.name or not is_dataclass(cls):
                continue
            schema = getattr(cls, "SCHEMA", None)
            if (
                isinstance(schema, str)
                and get_origin(get_type_hints(cls).get("SCHEMA")) is ClassVar
            ):
                if schema in documents:
                    raise ConfigurationError(f"{schema}: multiple JSON document classes")
                documents[schema] = cls
    return documents


def action_anchor(name: ActionName) -> str:
    return name.replace(" ", "-")


def document_anchor(schema: str) -> str:
    return schema.removeprefix("etl-craft/").replace("/", "-")


def action_documents(action: Action, documents: dict[str, type]) -> list[str]:
    """Find the published documents for an action, including union alternatives."""
    result = HOST_JSON.get(action.name, action.result)
    if result is None or action.streams:
        return []
    options = get_args(result) if get_origin(result) in (Union, UnionType) else (result,)
    schemas = []
    for cls in options:
        schema = getattr(cls, "SCHEMA", None)
        if isinstance(schema, str) and documents.get(schema) is cls:
            schemas.append(schema)
        elif action.method is not None or action.name in HOST_JSON:
            raise ConfigurationError(
                f"action {action.name}: result {cls} must be a documented JSON document class"
            )
    return schemas


def display_type(hint: object, links: dict[type, str]) -> str:
    origin, args = get_origin(hint), get_args(hint)
    if isinstance(hint, type) and hint in links:
        return f"[`{hint.__name__}`]({links[hint]})"
    if origin in (Union, UnionType):
        members = [display_type(item, links) for item in args if item is not type(None)]
        union = members[0] if len(members) == 1 else f"Union[{', '.join(members)}]"
        return f"Optional[{union}]" if type(None) in args else union
    if origin is Literal:
        return "`Literal[" + ", ".join(repr(item).replace("|", r"\|") for item in args) + "]`"
    if origin is not None:
        return f"{origin.__name__}[" + ", ".join(display_type(item, links) for item in args) + "]"
    if hint is Ellipsis:
        return "`...`"
    return f"`{getattr(hint, '__name__', str(hint))}`"


def request_default(item: Field[object]) -> str:
    if item.default is not MISSING:
        value = item.default.value if isinstance(item.default, Enum) else item.default
        return "`" + repr(value).replace("|", r"\|") + "`"
    if item.default_factory is not MISSING:
        factory = getattr(item.default_factory, "__name__", "factory")
        return f"`{factory}()`"
    return "—"


def action_details(name: ActionName, action: Action, documents: dict[str, type]) -> list[str]:
    schemas = action_documents(action, documents)
    response = ", ".join(f"[`{s}`](json-documents.md#{document_anchor(s)})" for s in schemas)
    if name in HOST_JSON:
        response = f"JSON output of `etl-craft {name} --json` ({response})"
    elif action.streams:
        response = "a byte stream"
    elif action.method is not None and action.result is None:
        response = "no content (204)"
    elif not response:
        response = "No JSON document (host-only)"
    lines = [f"### `{name}` {{ #{action_anchor(name)} }}", "", f"**Response:** {response}", ""]
    try:
        hints = get_type_hints(action.request)
        request = [item for item in fields(action.request) if item.init]
        if action.request is NoInput:
            return [*lines, "**Request:** none", ""]
        lines += ["| Request field | Type | Default | Required |", "| --- | --- | --- | --- |"]
        for item in request:
            required = item.default is MISSING and item.default_factory is MISSING
            lines.append(
                f"| `{item.name}` | {display_type(hints[item.name], {})} | "
                f"{request_default(item)} | {'yes' if required else 'no'} |"
            )
    except (NameError, TypeError, KeyError) as error:
        raise ConfigurationError(
            f"action {name}: cannot resolve request fields: {error}"
        ) from error
    return [*lines, ""]


def nested_types(hint: object) -> list[type]:
    if isinstance(hint, type) and is_dataclass(hint):
        return [hint]
    return [cls for arg in get_args(hint) for cls in nested_types(arg)]


def attribute_docstrings(cls: type) -> dict[str, str]:
    """Read the string literals immediately following annotated field definitions."""
    descriptions = {}
    for base in reversed(cls.__mro__):
        if not is_dataclass(base):
            continue
        node = ast.parse(dedent(getsource(base))).body[0]
        assert isinstance(node, ast.ClassDef)
        for assignment, following in zip(node.body, node.body[1:], strict=False):
            if (
                isinstance(assignment, ast.AnnAssign)
                and isinstance(assignment.target, ast.Name)
                and isinstance(following, ast.Expr)
                and isinstance(following.value, ast.Constant)
                and isinstance(following.value.value, str)
            ):
                descriptions[assignment.target.id] = following.value.value.strip()
    return descriptions


def result_table(cls: type, links: dict[type, str]) -> list[str]:
    doc = getdoc(cls)
    lines = [doc.splitlines()[0], ""] if doc and not doc.startswith(f"{cls.__name__}(") else []
    lines += ["| Field | Type | Description |", "| --- | --- | --- |"]
    schema = getattr(cls, "SCHEMA", None)
    if isinstance(schema, str):
        lines.append(f"| `schema` | `str` | `{schema}` |")
    hints = get_type_hints(cls)
    assert is_dataclass(cls)
    descriptions = attribute_docstrings(cls)
    for item in fields(cls):
        description = (
            getattr(item, "doc", None)
            or item.metadata.get("description")
            or descriptions.get(item.name, "")
        )
        description = description.partition("\n")[0].replace("|", r"\|")
        lines.append(f"| `{item.name}` | {display_type(hints[item.name], links)} | {description} |")
    return [*lines, ""]


def json_documents_page() -> str:
    """Render every versioned JSON document with links to the actions that return it."""
    documents = document_classes()
    returned_by: dict[str, list[str]] = {}
    for name, action in sorted(ACTIONS.items()):
        for schema in action_documents(action, documents):
            returned_by.setdefault(schema, []).append(
                f"[`{name}`](actions.md#action-{action_anchor(name)})"
            )
    links = {cls: f"#{document_anchor(schema)}" for schema, cls in documents.items()}
    lines = [
        "# JSON documents",
        "",
        "Versioned JSON documents generated from the code. Dates use ISO 8601 strings,",
        "enums use their values, and tuples are JSON arrays.",
        "",
    ]
    for schema in sorted(documents.keys() | OTHER_DOCUMENTS.keys()):
        _, kind, version = schema.split("/")
        lines += [
            f"## {kind} (version {version}) {{ #{document_anchor(schema)} }}",
            "",
            f"`{schema}`",
            "",
        ]
        if schema in OTHER_DOCUMENTS:
            lines += [OTHER_DOCUMENTS[schema], ""]
            continue
        cls = documents[schema]
        nested = [cls]
        for shape in nested:
            for hint in get_type_hints(shape).values():
                for item in nested_types(hint):
                    if item not in links:
                        qualified_name = f"{item.__module__}.{item.__qualname__}".replace(
                            ".", "-"
                        ).lower()
                        links[item] = f"#fields-{qualified_name}"
                        nested.append(item)
        lines += result_table(cls, links)
        lines += ["**Returned by:** " + (", ".join(returned_by.get(schema, [])) or "—"), ""]
        for item in nested[1:]:
            lines += [f"### `{item.__name__}` {{ {links[item]} }}", "", *result_table(item, links)]
    return "\n".join(lines)
