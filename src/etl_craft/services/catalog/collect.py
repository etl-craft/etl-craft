"""The documentation catalog: every pipeline, task, table, rule and script, and how they connect.

``build_catalog`` reads the Engine DB and works out the lineage of every active SQL task (see
``services.lineage``), then joins them into assets:

- a **table** for each SQL task's ``TARGET_OBJECT``, each table a SELECT reads, each business
  rule's referenced target, and each Python script's ``TARGET_OBJECT``; with its columns, the
  tasks that write and read it, the rules on it, and its writers' latest run;
- a **task** for each active task, with its parameters, documentation, lineage and latest run;
- a **pipeline**, a **business rule** and an **Python script** page each.

Tables are joined by name as lineage names them: lower case, without the active warehouse
database. Two kinds of edge connect them: column edges, one per target column and source
column, and table edges, one per source table and target table of a task. A SQL task whose
columns cannot be traced keeps its table edges, from the tables its SELECT reads, and its reason
is listed. Python ingestion lineage is explicitly declared with LINEAGE_SOURCE and LINEAGE_COLUMNS.
With ``with_warehouse``, existing tables get their warehouse column types and comments.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.config import ConnectorConfig
from etl_craft.config.project import task_script
from etl_craft.config.targets import active_catalog
from etl_craft.core import enums
from etl_craft.core.business_rules import RuleObservation
from etl_craft.core.conditions import pipeline_edge_kind
from etl_craft.core.enums import EdgeKind, GapState, Handler, ScriptKind, SqlAction, YesNo
from etl_craft.core.enums_lineage import DefinitionKind, LineageState
from etl_craft.core.errors import EtlCraftError, MetadataError
from etl_craft.core.redaction import public_parameters
from etl_craft.core.text import is_safe_identifier
from etl_craft.core.time import as_utc
from etl_craft.engine.environment import project_environment
from etl_craft.engine.project_scope import configured_project
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.business_rules import fetch_rule_observations
from etl_craft.engine.repository.catalog import (
    Consumption,
    LastRun,
    PipelineRow,
    RuleRow,
    RunSummary,
    TaskRow,
    TaskRunSummary,
    fetch_catalog_interventions,
    fetch_catalog_pipelines,
    fetch_catalog_rules,
    fetch_catalog_tables,
    fetch_catalog_tasks,
    fetch_consumption,
    fetch_documentation_versions,
    fetch_pipeline_runs,
    fetch_task_runs,
)
from etl_craft.engine.repository.intervention_rows import Intervention
from etl_craft.engine.repository.lineage import (
    LineageVersion,
    fetch_lineage_versions,
    fetch_version_edges,
)
from etl_craft.engine.repository.normalization import ObjectIdentity
from etl_craft.engine.repository.pauses import Pause, fetch_open_pauses
from etl_craft.engine.repository.source_columns import SourceColumn, fetch_source_columns
from etl_craft.engine.repository.tasks import TargetTask
from etl_craft.engine.repository.triggers import TriggerLink, fetch_trigger_links
from etl_craft.engine.repository.validation import (
    DependencyEdge,
    fetch_pipeline_edges,
    fetch_task_dependency_edges,
)
from etl_craft.handlers.lineage_mapping import MappingStep
from etl_craft.handlers.mapping_logic import MappingLogic
from etl_craft.handlers.parameters import package_parameters
from etl_craft.handlers.resources import LocalLocker
from etl_craft.handlers.sql.creation import writer_action
from etl_craft.handlers.sql.spec import read_action, read_setup_for
from etl_craft.handlers.sql.tables import AUDIT_COLUMNS
from etl_craft.handlers.sql.upload_controls import is_upload_control
from etl_craft.services.catalog import mapping
from etl_craft.services.catalog.gaps import WarehouseFinding, infers_output_columns, table_records
from etl_craft.services.catalog.live import read_definition, warehouse_comment
from etl_craft.services.catalog.lookups import CatalogLookups
from etl_craft.services.catalog.metrics import RunKpis as RunKpis
from etl_craft.services.catalog.metrics import run_kpis as run_kpis
from etl_craft.services.insights import Insights, measure, window
from etl_craft.services.lineage import Edge, TaskLineage, collect, stored_edge, table_name
from etl_craft.services.source_columns import nullable, warehouse_kind
from etl_craft.warehouse.connection import open_warehouse, task_warehouse_dialect, warehouse_dialect

logger = logging.getLogger(__name__)

EXTERNAL_PREFIX = "external:"
"""How the name of a script's external source is told apart from a warehouse table."""


@dataclass
class Column:
    """A column of a table: its name, and its type and comment when the warehouse gave them."""

    name: str
    data_type: str | None = None
    comment: str | None = None
    declared_type: str | None = None
    warehouse_type: str | None = None
    declared_nullable: str | None = None
    warehouse_nullable: str | None = None
    declared: bool = True
    warehouse_present: bool = False
    engine_managed: bool = False


@dataclass
class TableAsset:
    """A table, or a script's external source, and everything that touches it."""

    name: str
    columns: dict[str, Column] = field(default_factory=dict)
    writers: list[str] = field(default_factory=list)
    readers: list[str] = field(default_factory=list)
    rules: list[int] = field(default_factory=list)
    in_warehouse: bool = False
    warehouse_checked: bool = False
    warehouse_findings: list[WarehouseFinding] = field(default_factory=list)
    declared_kind: str | None = None
    warehouse_kind: str | None = None
    lineage_history: list[tuple[LineageVersion, list[Edge], list[Edge]]] = field(
        default_factory=list
    )
    declared_identity: ObjectIdentity | None = None
    documentation: str | None = None
    column_documentation: dict[str, str] = field(default_factory=dict)
    warehouse_comment: str | None = None
    ddl: str | None = None
    ddl_problem: str | None = None
    grants: tuple[str, ...] | None = None
    grants_problem: str | None = None

    @property
    def external(self) -> bool:
        """Whether this is a Python script's source rather than a warehouse table."""
        return self.name.startswith(EXTERNAL_PREFIX)

    @property
    def label(self) -> str:
        """The name shown: an external source without its prefix."""
        return self.name.removeprefix(EXTERNAL_PREFIX)

    def add_column(self, name: str) -> None:
        """Record a column, keeping the order columns are first seen in."""
        self.columns.setdefault(name, Column(name))


@dataclass(frozen=True)
class TableEdge:
    """A task reads ``source`` and writes ``target``."""

    source: str
    target: str
    task: str


@dataclass
class TaskAsset:
    """A task (inactive too), its lineage and runs; dependencies name PIPELINE_CODE.TASK_CODE."""

    row: TaskRow
    params: dict[str, str]
    documentation: str | None
    documentation_version: int | None
    target: str | None = None
    sources: tuple[str, ...] = ()
    lineage: dict[str, str | None] = field(
        default_factory=lambda: {"state": LineageState.DERIVED, "reason": None}
    )
    missing_sources: tuple[str, ...] = ()
    column_edges: list[Edge] = field(default_factory=list)
    mapping: tuple[MappingStep, ...] = ()
    execution: dict[str, object] = field(default_factory=dict)
    upstream: list[tuple[str, str]] = field(default_factory=list)
    downstream: list[tuple[str, str]] = field(default_factory=list)
    rules: list[int] = field(default_factory=list)
    runs: list[TaskRunSummary] = field(default_factory=list)

    @property
    def label(self) -> str:
        """``PIPELINE_CODE.TASK_CODE``."""
        return f"{self.row.pipeline_code}.{self.row.task_code}"

    @property
    def script(self) -> str | None:
        """The Python script a ``PYTHON`` or ``FILE_VALIDATION`` task runs."""
        if self.row.handler not in enums.SCRIPT_HANDLERS:
            return None
        return (self.params.get("SCRIPT_FILE") or "").strip() or None


@dataclass
class PipelineAsset:
    """An active pipeline, its tasks, the pipelines it depends on, and its recent runs.

    ``runs`` are its latest runs, newest first; ``run_changes`` what operators changed in each
    of them, by run; ``paused`` is its open pause.
    """

    row: PipelineRow
    tasks: list[str] = field(default_factory=list)
    depends_on: list[tuple[str, str]] = field(default_factory=list)
    depended_on_by: list[str] = field(default_factory=list)
    run_changes: dict[int, list[Intervention]] = field(default_factory=dict)
    paused: Pause | None = None
    runs: list[RunSummary] = field(default_factory=list)

    @property
    def interventions(self) -> list[Intervention]:
        """What operators changed in its last run."""
        if self.row.last_run_id is None:
            return []
        return self.run_changes.get(self.row.last_run_id, [])


@dataclass
class RuleAsset:
    """An active business rule and the table it checks."""

    row: RuleRow
    table: str
    observations: tuple[RuleObservation, ...] = ()
    logic: tuple[MappingLogic, ...] = ()

    @property
    def task(self) -> str:
        """The rule's task, ``PIPELINE_CODE.TASK_CODE``."""
        return f"{self.row.pipeline_code}.{self.row.task_code}"


@dataclass
class ScriptAsset:
    """A Python or validation script, the tasks that run it, and whether the file is there."""

    name: str
    tasks: list[str] = field(default_factory=list)
    exists: bool = False


@dataclass
class Catalog:
    """Every asset, and every edge between tables and between columns.

    ``built_from`` maps a run to the upstream runs it consumed; ``consumed_by`` maps an upstream
    run to the downstream runs that consumed it.
    """

    generated_at: datetime
    pipelines: dict[str, PipelineAsset]
    tasks: dict[str, TaskAsset]
    tables: dict[str, TableAsset]
    rules: dict[int, RuleAsset]
    scripts: dict[str, ScriptAsset]
    column_edges: list[Edge]
    table_edges: list[TableEdge]
    database: str | None = None
    built_from: dict[int, list[Consumption]] = field(default_factory=dict)
    consumed_by: dict[int, list[Consumption]] = field(default_factory=dict)
    compared_at: datetime | None = None
    warehouse_identity: str | None = None
    contract_version: str = ""
    sql_dialect: str | None = None
    trigger_links: list[TriggerLink] = field(default_factory=list)
    insights: Insights | None = None
    definition_edges: list[dict[str, str]] = field(default_factory=list)
    gate_wait_minutes: int = 0
    environment_label: str = ""
    project_code: str = ""
    show_definition: bool = False
    """``Docs_site.Show_definition``: pages show live DDL and task SQL and scripts."""

    @cached_property
    def lookups(self) -> CatalogLookups:
        """Per-page lookups, indexed once for document assembly."""
        return CatalogLookups.of(self)

    def where(self, table: str) -> tuple[str, str, str]:
        """Return a table's ``(database, schema, table)``; the active database when unnamed."""
        if table in self.tables and (identity := self.tables[table].declared_identity):
            return identity[0] or self.database or "", identity[1], identity[2]
        parts = table.split(".")
        if len(parts) == 3:
            return parts[0], parts[1], parts[2]
        if len(parts) == 2:
            return self.database or "", parts[0], parts[1]
        return self.database or "", "", table

    @property
    def untraced(self) -> list[TaskAsset]:
        """The SQL tasks whose column lineage could not be worked out."""
        return [
            task
            for task in self.tasks.values()
            if task.row.handler == Handler.SQL
            and task.row.active_flag == YesNo.YES
            and task.params.get("SQL_ACTION", "").upper() not in enums.WITHOUT_SELECT
            and task.lineage["reason"] is not None
        ]


def _pipeline_history(conn: Connection) -> tuple[dict[str, list[RunSummary]], list[TriggerLink]]:
    """Bound trigger links to the same recent runs as catalog history."""
    runs = fetch_pipeline_runs(conn)
    links = fetch_trigger_links(
        conn, [run.pipeline_run_id for rows in runs.values() for run in rows], project_only=True
    )
    return runs, links


@configured_project
def collect_catalog(
    engine: Engine,
    config: ConnectorConfig,
    *,
    with_warehouse: bool = False,
    record_lineage: bool = True,
) -> Catalog:
    """Read the Engine DB and return the catalog; lineage is stored as ``lineage`` stores it."""
    catalog_name = active_catalog(config) if config.warehouse is not None else None
    with engine.connect() as conn:
        definitions = fetch_source_columns(conn)
        objects = fetch_catalog_tables(conn)
        pipeline_rows = fetch_catalog_pipelines(conn)
        task_rows = fetch_catalog_tasks(conn)
        rule_rows = fetch_catalog_rules(conn)
        versions = fetch_documentation_versions(conn)
        params = mapping.definition_parameters(conn)
        pipeline_edges = fetch_pipeline_edges(conn, project_only=True)
        task_edges = fetch_task_dependency_edges(conn)
        paused = fetch_open_pauses(conn)
        pipeline_runs, trigger_links = _pipeline_history(conn)
        task_runs = fetch_task_runs(conn)
        consumption = fetch_consumption(conn)
        interventions = fetch_catalog_interventions(conn)
        changes = {
            code: {
                run.pipeline_run_id: interventions[run.pipeline_run_id]
                for run in runs
                if run.pipeline_run_id in interventions
            }
            for code, runs in pipeline_runs.items()
        }
    lineages = {lineage.task: lineage for lineage in collect(engine, config, record=record_lineage)}

    def name_of(object_ref: str) -> str:
        return table_name(object_ref.strip().split("."), catalog_name)

    catalog = Catalog(
        generated_at=datetime.now(UTC),
        trigger_links=trigger_links,
        pipelines={
            row.pipeline_code: PipelineAsset(
                row,
                run_changes=changes.get(row.pipeline_code, {}),
                paused=paused.get(row.pipeline_code),
                runs=pipeline_runs.get(row.pipeline_code, []),
            )
            for row in pipeline_rows
        },
        tasks={},
        tables={},
        rules={},
        scripts={},
        column_edges=[],
        table_edges=[],
        database=catalog_name,
    )
    for used in consumption:
        catalog.built_from.setdefault(used.pipeline_run_id, []).append(used)
        catalog.consumed_by.setdefault(used.upstream_run_id, []).append(used)
    for row in task_rows:
        task_params = params.get(row.task_id, {})
        task = TaskAsset(
            row,
            public_parameters(task_params, config.sensitive_patterns, package_parameters()),
            (task_params.get("DOCUMENTATION") or "").strip() or None,
            versions.get(row.task_id),
            runs=task_runs.get(row.task_id, []),
        )
        catalog.tasks[task.label] = task
        catalog.pipelines[row.pipeline_code].tasks.append(task.label)
        _connect_task(catalog, task, lineages.get(task.label), name_of, config)
    _declared_columns(catalog, definitions, name_of)
    _declared_objects(catalog, objects)
    _writers_order_first(catalog)
    for edge in pipeline_edges:
        if edge.pipeline_code in catalog.pipelines:
            catalog.pipelines[edge.pipeline_code].depends_on.append(
                (edge.depends_on_pipeline_code, edge.kind)
            )
        if edge.depends_on_pipeline_code in catalog.pipelines:
            catalog.pipelines[edge.depends_on_pipeline_code].depended_on_by.append(
                edge.pipeline_code
            )
    for dependency in task_edges:
        if not (dependency.depends_on_task_active and dependency.depends_on_pipeline_active):
            continue
        waiting = catalog.tasks.get(dependency.label)
        upstream = catalog.tasks.get(dependency.depends_on_label)
        if waiting is None or upstream is None:
            continue
        waiting.upstream.append((upstream.label, dependency.kind))
        upstream.downstream.append((waiting.label, dependency.kind))
    _finish(catalog, engine, rule_rows, name_of, config, task_edges)
    _compare_catalog(catalog, engine, config, with_warehouse)
    return catalog


def _finish(
    catalog: Catalog,
    engine: Engine,
    rule_rows: Sequence[RuleRow],
    name_of: Callable[[str], str],
    config: ConnectorConfig,
    task_edges: Sequence[DependencyEdge],
) -> None:
    """Attach the rules with their observations and the default-window Insights snapshot."""
    mapping.complete_definitions(catalog, config)
    for table in catalog.tables.values():
        _engine_columns(catalog, table, config)
    pipelines = {asset.row.pipeline_id: code for code, asset in catalog.pipelines.items()}
    with engine.connect() as conn:
        _rules(catalog, rule_rows, fetch_rule_observations(conn), name_of)
        kinds = {(edge.label, edge.depends_on_label): edge.kind for edge in task_edges}
        catalog.definition_edges = [
            {
                "kind": row.kind,
                "target": row.target,
                "source": row.source,
                "edge_kind": (
                    kinds.get((row.target, row.source), EdgeKind.CONDITION)
                    if row.kind == DefinitionKind.TASK
                    else pipeline_edge_kind(row.rule, row.source, row.qualified_name)
                ),
                "consume_repairs": row.consume_repairs,
                "condition": row.rule,
            }
            for row in conn.execute(statement(conn, "catalog_definition_dependencies"))
        ]
        catalog.insights = measure(conn, pipelines, *window())


def _compare_catalog(
    catalog: Catalog, engine: Engine, config: ConnectorConfig, requested: bool
) -> None:
    mapping.comparison_identity(catalog, config, requested)
    if requested and config.warehouse is not None and catalog.compared_at is not None:
        try:
            _add_warehouse_columns(catalog, engine, config)
        except (SQLAlchemyError, EtlCraftError) as error:
            for table in catalog.tables.values():
                if not table.external:
                    table.warehouse_findings.append(WarehouseFinding.unavailable(f"{error}"))
    mapping.check_sources(catalog)
    for task in catalog.tasks.values():
        task.lineage = mapping.lineage(task)
    for table in catalog.tables.values():
        for record in table_records(catalog, table):
            if record.state in (
                GapState.DEPLOYED_ONLY,
                GapState.CONFIG_ONLY,
                GapState.TYPE_MISMATCH,
                GapState.NULLABILITY_MISMATCH,
                GapState.KIND_MISMATCH,
            ):
                msg = (
                    f"schema drift: {record.column or table.name} {record.attribute}: "
                    f"{record.reason} declared={record.declared}; deployed={record.deployed}"
                )
                table.warehouse_findings.append(WarehouseFinding.schema_drift(msg))


def _table(catalog: Catalog, name: str) -> TableAsset:
    return catalog.tables.setdefault(name, TableAsset(name))


def _declared_columns(
    catalog: Catalog, definitions: Sequence[SourceColumn], name_of: Callable[[str], str]
) -> None:
    """Attach each contract column, and its documentation, to its table."""
    for definition in definitions:
        table = _table(catalog, name_of(definition.table_name))
        if prose := (definition.documentation or "").strip():
            table.column_documentation[definition.column_name.lower()] = prose
        if any(infers_output_columns(catalog.tasks[writer]) for writer in table.writers):
            continue
        column = definition.column_name.lower()
        table.columns.setdefault(column, Column(column))
        table.columns[column].data_type = definition.data_type
        table.columns[column].declared_type = definition.data_type
        table.columns[column].declared_nullable = definition.is_nullable
        table.declared_kind = definition.object_kind


def _declared_objects(
    catalog: Catalog, objects: list[tuple[ObjectIdentity, str | None, str | None]]
) -> None:
    for identity, kind, documentation in objects:
        name = table_name((part for part in identity if part), catalog.database)
        table = _table(catalog, name)
        resolved = identity[0] or catalog.database, identity[1], identity[2]
        if table.declared_identity and table.declared_identity != resolved:
            raise MetadataError(
                f"catalog object {name!r} conflates {table.declared_identity!r} and {resolved!r}; "
                "the current unquoted catalog cannot distinguish them; use distinct plain "
                "identifiers before generating documentation"
            )
        table.declared_identity = resolved
        table.declared_kind = kind
        table.documentation = (documentation or "").strip() or None


def _connect_task(
    catalog: Catalog,
    task: TaskAsset,
    lineage: TaskLineage | None,
    name_of: Callable[[str], str],
    config: ConnectorConfig,
) -> None:
    """Record what a task reads and writes, at table level and, for SQL, at column level."""
    params = task.params
    handler = task.row.handler
    if handler in (Handler.SQL, Handler.SQL_SCRIPT):
        written = (params.get("TARGET_OBJECT") or "").strip()
        task.target = (name_of(written) if written else None) or (
            lineage.target_object if lineage is not None else None
        )
        action = (params.get("SQL_ACTION") or "").strip().upper()
        if lineage is not None:
            task.sources = lineage.sources
            task.lineage["reason"] = lineage.error if handler == Handler.SQL else None
            task.mapping = lineage.mapping
            if action == SqlAction.SETUP_TABLE:
                action = (params.get("SETUP_FOR") or "").strip().upper()
            if action != SqlAction.DELETE_ROWS:
                task.column_edges = [
                    edge
                    for edge in lineage.edges
                    if action not in (SqlAction.SCD1_MERGE, SqlAction.SCD2_MERGE)
                    or not is_upload_control(edge.target_column)
                ]
    elif handler == Handler.PYTHON:
        written = (params.get("TARGET_OBJECT") or "").strip()
        task.target = name_of(written) if written else None
        source = (
            (params.get("LINEAGE_SOURCE") or "").strip()
            if params.get("SCRIPT_KIND") == ScriptKind.INGESTION
            else ""
        )
        task.sources = (f"{EXTERNAL_PREFIX}{source}",) if source else ()
        mapping.declare_columns(task)
    if task.script is not None:
        script = catalog.scripts.setdefault(task.script, ScriptAsset(task.script))
        script.tasks.append(task.label)
        try:
            path = task_script(config, handler, task.script)
            script.exists = path is not None and path.is_file()
        except EtlCraftError:
            script.exists = False
    _connect_tables(catalog, task, lineage)


def _connect_tables(catalog: Catalog, task: TaskAsset, lineage: TaskLineage | None) -> None:
    """Join every read and written table, including multi-target unmanaged scripts."""
    targets = lineage.targets if lineage is not None and lineage.targets else (task.target,)
    for target in targets:
        if target is not None:
            _table(catalog, target).writers.append(task.label)
    for source in task.sources:
        _table(catalog, source).readers.append(task.label)
        for target in targets:
            if target is not None and source != target:
                catalog.table_edges.append(TableEdge(source, target, task.label))
    for edge in task.column_edges:
        _table(catalog, edge.target_object).add_column(edge.target_column)
        if edge.source_object is not None and edge.source_column is not None:
            _table(catalog, edge.source_object).add_column(edge.source_column)
        catalog.column_edges.append(edge)


def _writers_order_first(catalog: Catalog) -> None:
    """Order each table's columns as the SELECTs that write it return them, then the rest."""
    written: dict[str, list[str]] = {}
    for task in catalog.tasks.values():
        for edge in task.column_edges:
            order = written.setdefault(edge.target_object, [])
            if edge.target_column not in order:
                order.append(edge.target_column)
    for name, order in written.items():
        table = catalog.tables[name]
        rest = {k: v for k, v in table.columns.items() if k not in order}
        table.columns = {column: table.columns[column] for column in order} | rest


def _add_warehouse_columns(catalog: Catalog, engine: Engine, config: ConnectorConfig) -> None:
    """Give each table the warehouse has its columns' types and comments, in warehouse order."""
    dialect = warehouse_dialect(config)
    default_catalog = active_catalog(config)
    with (
        open_warehouse(config, LocalLocker(engine, config)) as warehouse,
        warehouse.connect() as conn,
    ):
        for table in catalog.tables.values():
            if table.external:
                continue
            parts = (
                [table.declared_identity[0] or default_catalog, *table.declared_identity[1:]]
                if table.declared_identity
                else table.name.split(".")
            )
            if len(parts) == 2:
                parts = [default_catalog, *parts]
            if len(parts) != 3:
                msg = (
                    f"comparison unavailable: {table.name!r} needs schema.table or "
                    "catalog.schema.table; qualify the source SQL or table contract"
                )
                table.warehouse_findings.append(WarehouseFinding.unavailable(msg))
                continue
            database, schema, name = parts
            if not all(is_safe_identifier(part) for part in parts):
                msg = (
                    f"comparison unavailable: object components {tuple(parts)!r} require "
                    "quoted identifiers, unsupported by the current catalog; use plain "
                    "identifiers or retain an offline snapshot"
                )
                table.warehouse_findings.append(WarehouseFinding.unavailable(msg))
                continue
            known = table.columns
            try:
                dialect.load_table_metadata(conn, schema, name)
                rows = conn.execute(
                    text(
                        "SELECT * FROM information_schema.columns WHERE lower(table_name) = "
                        "lower(:t) AND lower(table_schema) = lower(:s) AND "
                        "lower(table_catalog) = lower(:c) ORDER BY ordinal_position"
                    ),
                    {"t": name, "s": schema, "c": database},
                ).mappings()
                found = [{str(k).lower(): v for k, v in row.items()} for row in rows]
                full_types = dialect.full_column_types(conn, ".".join(parts)) if found else {}
                kind = warehouse_kind(conn, config, table.name) if found else None
            except (SQLAlchemyError, EtlCraftError) as error:
                logger.warning("could not read the columns of %s: %s", table.name, error)
                table.warehouse_findings.append(WarehouseFinding.unavailable(f"{error}"))
                continue
            table.warehouse_checked = True
            if not found:
                note = "table is not deployed; metadata columns are retained"
                table.warehouse_findings.append(WarehouseFinding.not_deployed(note))
                continue
            table.in_warehouse = True
            table.columns = {}
            for row in found:
                column = str(row["column_name"]).lower()
                table.columns[column] = Column(
                    column,
                    full_types.get(column) or str(row.get("data_type") or "") or None,
                    warehouse_comment(row),
                    known[column].declared_type if column in known else None,
                    full_types.get(column) or str(row.get("data_type") or "") or None,
                    known[column].declared_nullable if column in known else None,
                    nullable(row.get("is_nullable")),
                    column in known,
                    True,
                    known[column].engine_managed if column in known else False,
                )
            for column, value in known.items():
                table.columns.setdefault(column, value)
            table.warehouse_kind = kind
            ddl = config.docs_site.show_definition
            read_definition(dialect, conn, table, ".".join(parts), ddl=ddl)


def _engine_columns(catalog: Catalog, table: TableAsset, config: ConnectorConfig) -> None:
    for writer in table.writers:
        task = catalog.tasks[writer]
        if task.row.handler != Handler.SQL or task.row.active_flag != YesNo.YES:
            continue
        try:
            action = read_action(task.params)
            dialect = task_warehouse_dialect(config, task.params) if config.warehouse else None
            if action == SqlAction.SETUP_TABLE:
                action = _setup_writer(catalog, table, task)
        except EtlCraftError as error:
            msg = f"comparison unavailable: {task.label}: {error}; correct the task parameters"
            table.warehouse_findings.append(WarehouseFinding.unavailable(msg))
            continue
        if action not in AUDIT_COLUMNS:
            continue
        for name in ("PIPELINE_RUN_ID", "ROW_ID", *AUDIT_COLUMNS[action]):
            column = table.columns.setdefault(name.lower(), Column(name.lower()))
            column.engine_managed = True
            column.declared_type = (
                "BIGINT"
                if name in ("ROW_ID", "PIPELINE_RUN_ID")
                else dialect.audit_column_contract(name)
                if dialect
                else None
            )


def _setup_writer(catalog: Catalog, table: TableAsset, task: TaskAsset) -> SqlAction:
    specified = read_setup_for(task.params.get("SETUP_FOR"), SqlAction.SETUP_TABLE)
    others = [
        TargetTask(other.row.task_id, other.row.task_code, read_action(other.params))
        for name in table.writers
        if name != task.label
        and (other := catalog.tasks[name]).row.pipeline_code == task.row.pipeline_code
        and infers_output_columns(other)
    ]
    return SqlAction(writer_action(specified, others, table.name))


def latest_run(runs: Iterable[LastRun | None]) -> LastRun | None:
    """Return the run that ended last, or ``None`` when none has."""
    finished = [run for run in runs if run is not None and run.end is not None]
    return max(finished, key=lambda run: as_utc(run.end), default=None)


def _edge_order(e: Edge) -> tuple[str, str, str, str, str]:
    return (e.target_column, e.source_object or "", e.source_column or "", e.task, e.transformation)


def _lineage_history(catalog: Catalog, engine: Engine) -> None:
    """Attach table versions and edge additions/removals using one history read."""
    with engine.connect() as conn:
        versions = fetch_lineage_versions(conn)
        edges = fetch_version_edges(conn, None)
    by_version: dict[int, set[Edge]] = {}
    for edge in edges:
        by_version.setdefault(edge.lineage_version_id, set()).add(
            stored_edge(edge, edge.task, catalog.database)
        )
    previous: dict[str, set[Edge]] = {}
    for version in versions:
        name = table_name(
            (version.catalog_name or "", version.schema_name, version.table_name), catalog.database
        )
        current = by_version.get(version.lineage_version_id, set())
        before = previous.get(name, set())
        _table(catalog, name).lineage_history.append(
            (
                version,
                sorted(current - before, key=_edge_order),
                sorted(before - current, key=_edge_order),
            )
        )
        previous[name] = current


@configured_project
def build_catalog(
    engine: Engine, config: ConnectorConfig, *, with_warehouse: bool = False
) -> Catalog:
    """Build current assets and attach their recorded lineage histories."""
    catalog = collect_catalog(engine, config, with_warehouse=with_warehouse)
    with engine.connect() as conn:
        catalog.project_code, environment = project_environment(conn)
        catalog.environment_label = environment.label
    _lineage_history(catalog, engine)
    return catalog


def _rules(
    catalog: Catalog,
    rule_rows: Sequence[RuleRow],
    observations: Sequence[RuleObservation],
    name_of: Callable[[str], str],
) -> None:
    """Attach rules and their measurements without inventing table-level key columns."""
    for rule_row in rule_rows:
        rule = RuleAsset(
            rule_row,
            name_of(rule_row.target_table),
            tuple(r for r in observations if r.business_rule_id == rule_row.business_rule_id),
        )
        rule.logic = mapping.rule_logic(catalog, rule)
        catalog.rules[rule_row.business_rule_id] = rule
        if rule.task in catalog.tasks:
            catalog.tasks[rule.task].rules.append(rule_row.business_rule_id)
        _table(catalog, rule.table).rules.append(rule_row.business_rule_id)
        if rule_row.key_column:
            _table(catalog, rule.table).add_column(rule_row.key_column.lower())
