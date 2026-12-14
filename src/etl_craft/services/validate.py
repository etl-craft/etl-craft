"""``validate``: check every active pipeline's metadata, reporting every problem at once.

A run finds a mistake in a task's definition only when it reaches that task, and some mistakes
not even then: an alert that runs before the tasks it reports on, or a ``HAS_DATA`` dependency
on a task that never reports rows. ``validate`` reads the Engine DB and the project's files, and
checks each active pipeline and task with the same code a run uses. It runs no tasks: SQL is
read and checked, Python scripts are parsed, not imported. Active source definitions are
compared with existing warehouse tables by the standalone validate command.

Each finding is a ``FAIL`` (a run would fail, hang or silently do something else) or a ``WARN``
(it works, but deserves attention, such as an unmanaged overlapping SQL write).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import ClassVar

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.config import ConnectorConfig
from etl_craft.config.project import python_script
from etl_craft.config.targets import active_catalog
from etl_craft.core.compatibility import input_refusal
from etl_craft.core.enums import (
    BusinessRuleLevel,
    EdgeKind,
    Handler,
    InputKind,
    SqlAction,
    YesNo,
)
from etl_craft.core.errors import ConditionError, EtlCraftError
from etl_craft.core.graph import build_graph
from etl_craft.core.landing import DeclaredColumn
from etl_craft.core.placement import ResourceRequest, resource_request
from etl_craft.core.script_kinds import script_kind
from etl_craft.core.text import code_problem, is_metadata_code, qualify
from etl_craft.dialects.business_rules import expand_scope, output_key
from etl_craft.dialects.query_analysis import managed_select_problem, output_columns, read_query
from etl_craft.engine.condition_edges import problem as condition_problem
from etl_craft.engine.connection import read_snapshot
from etl_craft.engine.held_positions import position_findings
from etl_craft.engine.project_scope import configured_project
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.business_rules import fetch_business_rules_for_task
from etl_craft.engine.repository.dependencies import fetch_pipeline_graph
from etl_craft.engine.repository.pipelines import (
    PIPELINE_PARAMETER_KINDS,
    current_project_id,
    pipeline_parameter_problems,
    resolve_pipeline_id,
)
from etl_craft.engine.repository.source_columns import SourceColumn, fetch_source_columns
from etl_craft.engine.repository.tasks import fetch_target_tasks, fetch_tasks_parameters
from etl_craft.engine.repository.validation import (
    ActiveTask,
    DependencyEdge,
    fetch_active_tasks,
    fetch_commit_positions,
    fetch_pipeline_parameters,
    fetch_task_dependency_edges,
)
from etl_craft.engine.timestamp_windows import source_pipeline_ids
from etl_craft.execution.event_probe import probe_sql
from etl_craft.execution.limits import task_timeout_seconds
from etl_craft.execution.retries import task_retry_policy
from etl_craft.handlers import (
    event_wait,
    file_validation,
    python_scripts,
    sql_script,
)
from etl_craft.handlers.business_rules import check_output, check_rule
from etl_craft.handlers.parameters import parameter_problems, pipeline_fail_options
from etl_craft.handlers.registry import TaskContext
from etl_craft.handlers.resources import LocalLocker
from etl_craft.handlers.sql import task_dialect
from etl_craft.handlers.sql.creation import contract_problem, writer_action
from etl_craft.handlers.sql.spec import MERGES, WRITERS, SqlTask, lifecycle_conflict, read_sql_task
from etl_craft.handlers.sql.tables import ENGINE_COLUMNS
from etl_craft.handlers.sql.watermarks import source_pipelines
from etl_craft.services.calendar_checks import schedule_findings
from etl_craft.services.condition_safety import PipelineVisibility, broken_conditions
from etl_craft.services.doctor import Status
from etl_craft.services.lineage import (
    dialect_and_catalog,
    extract,
    script_lineage,
    table_name,
)
from etl_craft.services.placement import Placement, placement
from etl_craft.services.seeds import cast_rows, discover
from etl_craft.services.source_columns import (
    definition_problem,
    drift,
    engine_written_tables,
    warehouse_columns,
)
from etl_craft.services.stewardship_checks import graph_problems, sql_problems, validation_problems
from etl_craft.services.trigger_validation import trigger_definition, trigger_graph_problems
from etl_craft.warehouse.connection import (
    build_warehouse_engine,
    open_warehouse,
    warehouse_dialect,
)

ROWS_REPORTED = frozenset(WRITERS)
"""The SQL actions that report the rows in their target, which a ``HAS_DATA`` edge needs."""

FULL_REPLACE = frozenset({SqlAction.CREATE_TABLE, SqlAction.OVERWRITE_TABLE})
"""The SQL actions that rebuild every row of their target, and so every ``ROW_ID``."""


@dataclass(frozen=True)
class Finding:
    """One problem: where it is (a pipeline, or ``PIPELINE.TASK``), how bad, and what it is."""

    where: str
    status: Status
    message: str


@dataclass
class Report:
    """What ``validate`` checked and found."""

    SCHEMA: ClassVar[str] = "etl-craft/validation/1"
    pipelines: int = 0
    tasks: int = 0
    findings: list[Finding] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        """Whether any finding is a ``FAIL``."""
        return any(f.status is Status.FAIL for f in self.findings)

    def fail(self, where: str, message: str) -> None:
        """Record a problem that fails, hangs or silently changes a run."""
        self.findings.append(Finding(where, Status.FAIL, message))

    def warn(self, where: str, message: str) -> None:
        """Record something that works but deserves a look."""
        self.findings.append(Finding(where, Status.WARN, message))


@dataclass(frozen=True)
class _Metadata:
    """Every active task with its parameters, and every active dependency."""

    tasks: list[ActiveTask]
    params: dict[int, dict[str, str]]
    edges: list[DependencyEdge]
    pipeline_parameters: list[tuple[str, object]]
    pipeline_codes: list[str]
    placement: Placement
    commit_positions: dict[int, str | None]


@configured_project
def validate(
    engine: Engine,
    config: ConnectorConfig,
    pipeline_code: str | None = None,
    *,
    condition_visibility: PipelineVisibility | None = None,
) -> Report:
    """Check the warehouse driver and metadata without running tasks."""
    if config.warehouse is not None:
        build_warehouse_engine(config).dispose()
    with read_snapshot(engine) as conn:
        report = validate_snapshot(conn, engine, config, pipeline_code)
        for item in broken_conditions(
            conn, current_project_id(), config.project, condition_visibility
        ):
            if pipeline_code is None or item.upstream.partition(".")[0] == pipeline_code:
                report.fail(item.upstream, item.message)
        return report


def validate_snapshot(
    conn: Connection, engine: Engine, config: ConnectorConfig, pipeline_code: str | None = None
) -> Report:
    """Check metadata and source definitions from the caller's stable Engine DB view."""
    report = validate_on(conn, config, pipeline_code)
    report.findings.extend(environment_findings(conn, engine, config))
    return report


def environment_findings(
    conn: Connection, engine: Engine, config: ConnectorConfig
) -> list[Finding]:
    """Check objects that require warehouse access or an external project input."""
    report = Report()
    definitions = fetch_source_columns(conn)
    dialect, catalog = dialect_and_catalog(config)
    grouped: dict[str, list[SourceColumn]] = {}
    for column in definitions:
        if definition_problem(column, dialect) is None:
            grouped.setdefault(table_name(column.table_name.split("."), catalog), []).append(column)
    if config.warehouse is not None and grouped:
        try:
            with (
                open_warehouse(config, LocalLocker(engine, config)) as warehouse,
                warehouse.connect() as warehouse_conn,
            ):
                written = engine_written_tables(conn, catalog)
                stored = warehouse_dialect(config).evolution_column_type
                for table, declared in grouped.items():
                    # Compare with the type the warehouse stores for the declared one.
                    columns = [replace(c, data_type=stored(c.data_type)) for c in declared]
                    found = warehouse_columns(warehouse_conn, config, table)
                    for message in drift(columns, found, dialect, engine_written=table in written):
                        report.fail(f"source {table}", f"schema drift: {message}")
        except (EtlCraftError, SQLAlchemyError) as error:
            report.fail(
                "source definitions",
                f"could not compare source definitions with the warehouse: {error}; restore "
                f"the warehouse connection and run validate again",
            )
    try:
        seeds = discover(config)
        if seeds:
            with (
                open_warehouse(config, LocalLocker(engine, config)) as warehouse,
                warehouse.connect() as warehouse_conn,
            ):
                for seed in seeds:
                    try:
                        cast_rows(warehouse_conn, seed)
                    except EtlCraftError as error:
                        report.fail(f"seed {seed.target}", str(error))
    except (EtlCraftError, OSError) as error:
        report.fail("seeds", str(error))
    from etl_craft.engine.privacy import problems as privacy_problems

    for message in privacy_problems(conn, config):
        report.fail("privacy", message)
    from etl_craft.services.erasure import problems_on

    for message in problems_on(conn, engine, config, check_coverage=False):
        report.fail("erasure", message)
    return report.findings


def validate_on(
    conn: Connection, config: ConnectorConfig, pipeline_code: str | None = None
) -> Report:
    """``validate`` on an open connection, including any changes it has not committed yet."""
    if pipeline_code is not None:
        resolve_pipeline_id(conn, pipeline_code)
    tasks = fetch_active_tasks(conn)
    pipeline_parameters = fetch_pipeline_parameters(conn)
    data = _Metadata(
        tasks=tasks,
        placement=placement(conn, config) if tasks else Placement({}, {}, None),
        params=fetch_tasks_parameters(conn, [task.task_id for task in tasks]),
        edges=fetch_task_dependency_edges(conn),
        pipeline_parameters=pipeline_parameters,
        pipeline_codes=[code for code, _ in pipeline_parameters],
        commit_positions=fetch_commit_positions(conn),
    )
    report = Report()
    project = conn.execute(
        statement(conn, "project_by_code"), {"code": config.project}
    ).one_or_none()
    issue = None if project is None else condition_problem(conn, int(project.project_id))
    dialect, _ = dialect_and_catalog(config)
    for row in conn.execute(statement(conn, "inactive_table_columns")):
        report.fail(
            "source contract",
            f"COLUMN_ID={row.column_id} is active under inactive "
            f"TABLE_ID={row.table_id}; retire its columns or reactivate the table",
        )
    for definition in fetch_source_columns(conn):
        problem = definition_problem(definition, dialect)
        if problem:
            report.fail(f"source {definition.table_name}.{definition.column_name}", problem)

    def mine(where: str) -> bool:
        return pipeline_code is None or where.split(".", 1)[0] == pipeline_code

    # A pipeline's graph findings can come from a pipeline its conditions read.
    relevant = {code for code in data.pipeline_codes if mine(code)} | {
        edge.depends_on_pipeline_code for edge in data.edges if mine(edge.pipeline_code)
    }
    for where, problem in schedule_findings(conn, config.timezone):
        report.fail(where, problem)
    _pipelines(conn, config, data, report, (issue, relevant))
    _dependencies(data, report)
    _target_writers(config, data, report, mine)

    # Every task check reports under its own task, so other pipelines' tasks add nothing here.
    for task in data.tasks:
        if mine(task.label):
            _task(conn, config, data, task, report)

    report.findings = [f for f in report.findings if mine(f.where) or f.where.startswith("source ")]
    if issue is not None:
        from etl_craft.services.config_files import condition_location, config_directory

        where = condition_location(config_directory(config), issue)
        column = "START_CONDITION" if "START_CONDITION" in issue else "RUN_CONDITION"
        report.fail(where, f"column {column}: {issue}")
    report.pipelines = sum(1 for code in data.pipeline_codes if mine(code))
    report.tasks = sum(1 for task in data.tasks if mine(task.label))
    return report


def _pipelines(
    conn: Connection,
    config: ConnectorConfig,
    data: _Metadata,
    report: Report,
    scope: tuple[str | None, set[str]],
) -> None:
    condition_issue, relevant = scope
    invalid_pipeline = (condition_issue or "").partition(" RUN_CONDITION ")[0].rpartition(".")[0]
    for code, stored in data.pipeline_parameters:
        if not is_metadata_code(code):
            report.fail(code, code_problem("PIPELINE_CODE", code))
        problems, unknown = pipeline_parameter_problems(stored)
        for problem in problems:
            report.fail(code, problem)
        for name in unknown:
            report.fail(
                code,
                f"CFG_PIPELINES.PIPELINE_PARAMETERS contains unknown key {name!r}; "
                f"allowed keys: {', '.join(PIPELINE_PARAMETER_KINDS)}; "
                "remove the unknown key or replace it with an allowed key; "
                + input_refusal(InputKind.PARAMETER, name),
            )
        if code == invalid_pipeline or code not in relevant:
            continue
        try:
            pipeline_id = resolve_pipeline_id(conn, code)
            for where, message in graph_problems(conn, pipeline_id, data.tasks, data.edges):
                report.fail(where, message)
            graph = fetch_pipeline_graph(conn, pipeline_id)
            build_graph(graph.tasks, graph.same_pipeline_edges)
        except EtlCraftError as error:
            report.fail(code, str(error))
            continue
    for code, problem in trigger_graph_problems(conn):
        report.fail(code, problem)


def _dependencies(data: _Metadata, report: Report) -> None:
    by_id = {task.task_id: task for task in data.tasks}
    for edge in data.edges:
        cross = edge.depends_on_pipeline_code != edge.pipeline_code
        if edge.written_pipeline_id is not None and (
            edge.written_pipeline_id != edge.depends_on_pipeline_id
        ):
            report.fail(
                edge.label,
                f"the dependency on {edge.depends_on_label} has DEPENDS_ON_PIPELINE_ID="
                f"{edge.written_pipeline_id}, but that task belongs to pipeline "
                f"{edge.depends_on_pipeline_code} (PIPELINE_ID={edge.depends_on_pipeline_id})",
            )
        if cross and not (edge.depends_on_task_active and edge.depends_on_pipeline_active):
            what = "task" if not edge.depends_on_task_active else "pipeline"
            report.fail(
                edge.label,
                f"depends on {edge.depends_on_label}, whose {what} is inactive and no longer "
                "runs, so once its last run is consumed the dependency is never satisfied "
                "again; change RUN_CONDITION to remove the reference, or reactivate it",
            )
        upstream = by_id.get(edge.depends_on_task_id)
        if upstream is None:
            continue
        try:
            kind = edge.kind
        except ConditionError as error:
            report.fail(edge.label, f"RUN_CONDITION {error}; correct the condition and deploy")
            continue
        if kind == EdgeKind.HAS_DATA:
            reason = _no_rows_reason(upstream, data.params[upstream.task_id])
            if reason:
                report.fail(
                    edge.label,
                    f"RUN_CONDITION reads {edge.depends_on_label}.HAS_DATA, which {reason}, so "
                    "the condition is never met and the task is always skipped; use SUCCESS",
                )


def _no_rows_reason(task: ActiveTask, params: Mapping[str, str]) -> str | None:
    if task.handler == Handler.SQL:
        action = (params.get("SQL_ACTION") or "").strip().upper()
        if action and action not in ROWS_REPORTED:
            return f"is a {action} task and reports no target rows"
        return None
    if task.handler in (Handler.BUSINESS_RULES, Handler.ALERT, Handler.EVENT_WAIT):
        return f"is a {task.handler} task and reports no target rows"
    return None


def _task(
    conn: Connection, config: ConnectorConfig, data: _Metadata, task: ActiveTask, report: Report
) -> None:
    params = data.params[task.task_id]
    where = task.label
    if not is_metadata_code(task.task_code):
        report.fail(where, code_problem("TASK_CODE", task.task_code))
    try:
        from etl_craft.handlers.declared_lineage import validate as validate_lineage

        validate_lineage(conn, task.task_id, params, task.handler, where)
        request = resource_request(task.handler, params, where)
        data.placement.check(
            where,
            ResourceRequest(0, 0) if task.handler == Handler.EVENT_WAIT else request,
            params.get("POOL", data.placement.default_pool),
        )
        pipeline_fail_options(params)
        task_timeout_seconds(params, config)
        task_retry_policy(params, config, task.handler)
    except EtlCraftError as error:
        report.fail(where, str(error))
    for problem in parameter_problems(task.handler, params):
        report.fail(where, problem)
    context = _context(config, task, params)
    check = CHECKS.get(task.handler)
    if check is None:
        return
    try:
        for problem in check(conn, context, data):
            report.fail(where, problem)
    except EtlCraftError as error:
        report.fail(where, str(error))
    if task.handler == Handler.SQL_SCRIPT:
        _script_overlap(context, data, report)
    for warning in _unread_sql(conn, context):
        report.warn(where, warning)
    for failed, finding in position_findings(data.commit_positions.get(task.pipeline_id), params):
        (report.fail if failed else report.warn)(where, finding)


def _unread_sql(conn: Connection, context: TaskContext) -> list[str]:
    """Name each SELECT of the task that sqlglot cannot read in the warehouse's dialect."""
    if context.config.warehouse is None:
        return []
    dialect, _ = dialect_and_catalog(context.config)
    found: list[tuple[str, str, str]] = []
    if context.handler == Handler.BUSINESS_RULES:
        found = [
            (
                f"business rule {rule.business_rule_name!r}",
                rule.business_rule_sql,
                rule.business_rule_level,
            )
            for rule in fetch_business_rules_for_task(conn, context.task_id)
        ]
    warnings = [
        f"{where}: BUSINESS_RULE_SQL has no $$rows_in_scope; use FROM $$rows_in_scope to avoid "
        "checking rows outside this run (returned keys are still intersected with its scope)"
        for where, sql, level in found
        if level == BusinessRuleLevel.ROW and expand_scope(sql) == sql
    ]
    return warnings + [
        f"{where}: sqlglot cannot read it as {dialect or 'standard'} SQL ({reading.unparsed}); "
        "the warehouse decides when the task runs, and column lineage cannot trace it"
        for where, sql, _level in found
        if (reading := read_query(expand_scope(sql), dialect)).unparsed is not None
    ]


def _context(config: ConnectorConfig, task: ActiveTask, params: Mapping[str, str]) -> TaskContext:
    return TaskContext(
        config=config,
        pipeline_id=task.pipeline_id,
        pipeline_code=task.pipeline_code,
        task_id=task.task_id,
        task_code=task.task_code,
        pipeline_run_id=0,
        task_run_id=0,
        attempt=0,
        handler=task.handler,
        refresh_type=task.refresh_type,
        task_params=params,
    )


def _target_writers(
    config: ConnectorConfig, data: _Metadata, report: Report, mine: Callable[[str], bool]
) -> None:
    """Compare active writers across pipelines using their resolved, qualified targets.

    Writers of one target must share a table format and, when they merge, a merge action. Only
    writers of a target that a selected pipeline's task also writes are compared.
    """
    if config.warehouse is None:
        return
    catalog = active_catalog(config)

    def written(task: ActiveTask) -> str:
        try:
            return qualify(data.params[task.task_id].get("TARGET_OBJECT", ""), catalog).lower()
        except EtlCraftError:
            return ""  # Each task's definition check reports a malformed target.

    sql = [task for task in data.tasks if task.handler == Handler.SQL]
    wanted = {written(task) for task in sql if mine(task.label)}
    targets: dict[str, list[tuple[str, str, SqlAction]]] = {}
    for task in sql:
        if written(task) not in wanted:
            continue
        context = _context(config, task, data.params[task.task_id])
        try:
            spec = read_sql_task(context)
            dialect = task_dialect(context)
        except EtlCraftError:
            # Each task's definition check reports invalid parameters separately.
            continue
        if spec.action in {SqlAction.DROP_TABLE, SqlAction.CREATE_VIEW}:
            continue
        target = qualify(spec.target_object, catalog).lower()
        targets.setdefault(target, []).append((task.label, dialect.spec.table_format, spec.action))
    for target, writers in targets.items():
        merges = [(label, action) for label, _, action in writers if action in MERGES]
        if len({action for _, action in merges}) > 1:
            listed = tuple(f"{label} ({action})" for label, action in merges)
            for label, _ in merges:
                report.fail(label, lifecycle_conflict(target, listed))
        if len({table_format for _, table_format, _ in writers}) < 2:
            continue
        listed_formats = ", ".join(f"{label} ({fmt})" for label, fmt, _ in writers)
        for label, _, _ in writers:
            report.fail(
                label,
                f"{target}: tasks resolve to different table formats: {listed_formats}; "
                "use the same TABLE_FORMAT for every task writing this target, "
                "or give different formats separate TARGET_OBJECTs",
            )


def _sql(conn: Connection, context: TaskContext, data: _Metadata) -> list[str]:
    spec = read_sql_task(context)
    from etl_craft.services.rule_scopes import validate_scopes

    validate_scopes(conn, context, spec)
    source_pipeline_ids(conn, source_pipelines(context.task_params))
    if context.config.warehouse is None:
        return ["a SQL task needs a Warehouse section in craft-connector.yml"]
    dialect = task_dialect(context)
    if problems := sql_problems(conn, context, spec):
        return problems
    problem = dialect.unsupported_storage_problem(
        context.task_params
    ) or dialect.task_storage_problem(context.task_params)
    if problem is not None:
        return [problem]
    if spec.select_sql is not None:
        sqlglot_dialect, _ = dialect_and_catalog(context.config)
        if problem := managed_select_problem(spec.select_sql, sqlglot_dialect, spec.source):
            return [problem]
    if problems := _timestamp_definitions(conn, context, spec):
        return problems
    if spec.action == SqlAction.SETUP_TABLE:
        return _setup(conn, context, spec)
    if spec.action == SqlAction.CREATE_VIEW:
        if not dialect.views:
            return [
                f"{dialect.spec.display_name} cannot create views where its tables live; "
                "use OVERWRITE_TABLE to keep the result as a table"
            ]
        if spec.secure_view and dialect.secure_view is None:
            return [
                f"SECURE_VIEW: {dialect.spec.display_name} has no secure views; set it to "
                "false or remove it"
            ]
        return []
    if spec.select_sql is not None:
        sqlglot_dialect, _ = dialect_and_catalog(context.config)
        names = output_columns(spec.select_sql, dialect=sqlglot_dialect) or []
        reserved = [name for name in names if name.lower() in ENGINE_COLUMNS]
        if reserved:
            return [
                f"the SELECT returns {', '.join(reserved)}, which etl-craft writes itself; "
                "leave them out, or alias them"
            ]
    return []


def _setup(conn: Connection, context: TaskContext, spec: SqlTask) -> list[str]:
    """Check SETUP_TABLE's writer and that its target's contract can build the table."""
    others = fetch_target_tasks(conn, context.pipeline_id, context.task_id)
    writer_action(spec.setup_for, others, spec.target_object)
    problem = contract_problem(spec.target_object, _declared(conn, context, spec))
    return [] if problem is None else [problem]


def _declared(conn: Connection, context: TaskContext, spec: SqlTask) -> list[DeclaredColumn]:
    catalog = active_catalog(context.config)
    target = qualify(spec.target_object, catalog).lower()
    return [
        (c.column_name, c.data_type, c.is_nullable)
        for c in fetch_source_columns(conn)
        if qualify(c.table_name, catalog).lower() == target
    ]


def _business_rules(conn: Connection, context: TaskContext, data: _Metadata) -> list[str]:
    config = context.config
    if config.warehouse is None:
        return ["a BUSINESS_RULES task needs a Warehouse section in craft-connector.yml"]
    rules = fetch_business_rules_for_task(conn, context.task_id)
    if not rules:
        return [
            f"task {context.task_code} has HANDLER=BUSINESS_RULES but no active row in "
            "CFG_BUSINESS_RULES"
        ]
    catalog = active_catalog(config)
    rebuilt = {
        table_name(params.get("TARGET_OBJECT", "").split("."), catalog): (task.label, action)
        for task in data.tasks
        if task.handler == Handler.SQL
        for params in [data.params[task.task_id]]
        if (action := (params.get("SQL_ACTION") or "").strip().upper()) in FULL_REPLACE
    }
    problems: list[str] = []
    for rule in rules:
        try:
            dialect = dialect_and_catalog(config)[0]
            checked = check_rule(rule, catalog, dialect)
            if (
                rule.business_rule_level == BusinessRuleLevel.TABLE
                or output_key(rule.business_rule_sql, rule.business_rule_key_column or "", dialect)
                is None
            ):
                # Schema-only reads cannot reserve the Engine DB during a deploy's config step.
                with open_warehouse(config) as warehouse:
                    check_output(checked, context, warehouse)
        except EtlCraftError as error:
            problems.append(str(error))
            continue
        writer = rebuilt.get(table_name(rule.target_table.split("."), catalog))
        if (rule.business_rule_key_column or "").upper() == "ROW_ID" and writer is not None:
            problems.append(
                f"business rule {rule.business_rule_name!r}: BUSINESS_RULE_KEY_COLUMN is "
                f"ROW_ID, but {writer[0]} rebuilds {rule.target_table} with {writer[1]}, which "
                "gives every row a new ROW_ID; flags recorded against the old ones are never "
                "cleared. Key the rule on a column that identifies the row across runs"
            )
    return problems


def _python(conn: Connection, context: TaskContext, data: _Metadata) -> list[str]:
    params = context.task_params
    script_kind(params, f"{context.pipeline_code}.{context.task_code}")
    name = (params.get("SCRIPT_FILE") or "").strip()
    if not name:
        return ["SCRIPT_FILE is required for HANDLER=PYTHON, such as python_scripts/load.py"]
    path = python_script(context.config, name)
    python_scripts.parse_input_params(params.get("INPUT_PARAMS"))
    problem = python_scripts.script_definition_problem(path, name)
    return [problem] if problem else []


def _alert(conn: Connection, context: TaskContext, data: _Metadata) -> list[str]:
    from etl_craft.config.resolve import check_channel_secret
    from etl_craft.core.alerts import AlertKind, triggers
    from etl_craft.engine.queries import statement
    from etl_craft.engine.repository.pipelines import current_project_id
    from etl_craft.handlers.alert_message import parameter_problems
    from etl_craft.handlers.email_templates import validate_templates

    params = context.task_params
    name = params.get("ALERT_CHANNEL")
    if not name:
        return [
            "ALERT_CHANNEL is required for HANDLER=ALERT; name a project alert channel "
            "(etl-craft alert-channel list shows them)"
        ]
    channel = conn.execute(
        statement(conn, "alert_channel"),
        {"project_id": current_project_id(), "channel_name": name},
    ).one_or_none()
    if channel is None or channel.active_flag != YesNo.YES:
        return [
            f"ALERT_CHANNEL={name!r}: missing or inactive; "
            "ask an administrator to create or enable the project channel with "
            "`etl-craft alert-channel set`"
        ]
    for variable in (channel.url_secret, channel.signing_secret):
        if variable is not None:
            check_channel_secret(context.config, f"channel {name}", variable)
    triggers(params.get("ALERT_ON", channel.default_alert_on))
    kind = AlertKind(channel.kind)
    problems = parameter_problems(params, kind)
    conditions = {(e.pipeline_code, e.task_code): e.run_condition for e in data.edges}
    condition = conditions.get((context.pipeline_code, context.task_code))
    if condition and params.get("ALERT_ON"):
        problems.append(
            f"RUN_CONDITION={condition!r} with ALERT_ON={params['ALERT_ON']!r}: a condition "
            "alert sends when its condition is true, an end alert when the run ends; remove "
            "ALERT_ON for a condition alert or RUN_CONDITION for an end alert"
        )
    if kind == AlertKind.EMAIL:
        problems.extend(validate_templates(context.config, params))
        if context.config.email is None:
            problems.insert(
                0,
                f"ALERT_CHANNEL={name!r} is an EMAIL channel, which needs an Email section in "
                "craft-connector.yml",
            )
    return problems


def _event_wait(conn: Connection, context: TaskContext, data: _Metadata) -> list[str]:
    event = event_wait.read_event(context.config, context.task_params)
    if event.key_column:
        probe_sql(context.config, event, 30, None)
    return []


def _run_pipeline(conn: Connection, context: TaskContext, data: _Metadata) -> list[str]:
    trigger_definition(conn, context.pipeline_id, context.task_params)
    return []


def _sql_script(conn: Connection, context: TaskContext, data: _Metadata) -> list[str]:
    sql_script.read_script(context)
    return []


def _file_validation(conn: Connection, context: TaskContext, data: _Metadata) -> list[str]:
    file_validation.settings(context)
    return validation_problems(conn, context)


CHECKS: dict[str, Callable[[Connection, TaskContext, _Metadata], list[str]]] = {
    Handler.FILE_VALIDATION: _file_validation,
    Handler.EVENT_WAIT: _event_wait,
    Handler.RUN_PIPELINE: _run_pipeline,
    Handler.SQL: _sql,
    Handler.SQL_SCRIPT: _sql_script,
    Handler.BUSINESS_RULES: _business_rules,
    Handler.PYTHON: _python,
    Handler.ALERT: _alert,
}
"""Each handler's checks; each raises or returns the problems it finds."""


def _script_overlap(context: TaskContext, data: _Metadata, report: Report) -> None:
    try:
        script = sql_script.read_script(context)
    except EtlCraftError:
        return
    lineage = script_lineage(";\n".join(script.statements), context.task_code, context.config)
    _, catalog = dialect_and_catalog(context.config)
    for task in data.tasks:
        if task.handler != Handler.SQL:
            continue
        target = table_name(data.params[task.task_id].get("TARGET_OBJECT", "").split("."), catalog)
        if target in lineage.targets:
            report.warn(
                f"{context.pipeline_code}.{context.task_code}",
                f"unmanaged SQL_SCRIPT writes {target}, also targeted by managed task "
                f"{task.label}; it bypasses managed hashes, ROW_ID and target locks",
            )


def _timestamp_definitions(conn: Connection, context: TaskContext, spec: SqlTask) -> list[str]:
    """Check known timestamp storage without requiring targets to exist before setup."""
    dialect = task_dialect(context)
    catalog = active_catalog(context.config)
    wanted: set[tuple[str, str]] = set()
    if spec.action in {SqlAction.SCD1_MERGE, SqlAction.SCD2_MERGE, SqlAction.OVERWRITE_TABLE} or (
        spec.action == SqlAction.DELETE_ROWS and not spec.hard_delete
    ):
        wanted.add((qualify(spec.target_object, catalog).lower(), "update_date"))
    if spec.bounded and spec.watermark is not None and spec.select_sql is not None:
        wanted.update(
            (qualify(edge.source_object, catalog).lower(), edge.source_column.lower())
            for edge in extract(
                spec.select_sql,
                spec.target_object,
                dialect=dialect.sqlglot_dialect,
                catalog=catalog,
            )
            if edge.target_column.lower() == spec.watermark.column.lower()
            and edge.source_object is not None
            and edge.source_column is not None
        )
    return [
        problem
        for column in fetch_source_columns(conn)
        if (qualify(column.table_name, catalog).lower(), column.column_name.lower()) in wanted
        if (
            problem := dialect.timestamp_precision_problem(
                column.table_name, column.column_name, column.data_type
            )
        )
    ]
