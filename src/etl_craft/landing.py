"""Bounded staging, load-rule screening and fenced publication for script-owned landings."""

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from etl_craft.core.actor import current_actor
from etl_craft.core.enums import Handler
from etl_craft.core.errors import HandlerError, SqlGuardError
from etl_craft.core.landing import LandingWrite, current_item
from etl_craft.core.load_rules import extract_load_rule_counts
from etl_craft.core.task_parameter_specs import SKIP_REJECTS_OVER_LIMIT_SPEC
from etl_craft.core.task_parameters import read_bool

if TYPE_CHECKING:
    from etl_craft.scripting import ScriptTask


def replace_landing(
    task: "ScriptTask", rows: Iterable[Mapping[str, object]], *, item_key: str | None
) -> int:
    """Refuse foreign item scopes before reading metadata or opening the warehouse."""
    item = current_item.get()
    if (item_key is not None and item != (task.task_run_id, item_key)) or (
        item_key is None and item is not None
    ):
        raise HandlerError(
            f"{task.pipeline_code}.{task.task_code}: item_key={item_key!r}; expected the "
            "current fan_out item key; remedy: replace only this item inside its function"
        )
    if task._landing is None or (contract := task._landing()) is None or not contract.columns:
        raise HandlerError(
            f"{task.pipeline_code}.{task.task_code}: replace_landing has no declared target "
            "and CFG_COLUMNS types; remedy: declare the landing table and all business columns"
        )
    from etl_craft.config.targets import active_catalog
    from etl_craft.engine import locks
    from etl_craft.warehouse.connection import warehouse_dialect, warehouse_relation
    from etl_craft.warehouse.landing import publish

    warehouse_relation(task.config, contract.target)
    if task._locks is None:
        raise HandlerError(
            f"{task.pipeline_code}.{task.task_code}: replace_landing needs an admitted target "
            "lock; run through etl-craft"
        )
    task_label = f"{task.pipeline_code}.{task.task_code}"
    scope_label = f"{task_label} (item {item_key})" if item_key is not None else task_label
    full_label = f"{scope_label} replace_landing {contract.target}"
    rules = task._load_rules() if task._load_rules is not None else ()
    skip_over = read_bool(
        task.task_params, SKIP_REJECTS_OVER_LIMIT_SPEC, task=task_label, handler=Handler.PYTHON
    )
    lock = locks.target(contract.target, active_catalog(task.config))
    write = LandingWrite(
        contract,
        task.pipeline_id,
        task.pipeline_run_id,
        task.task_run_id,
        item_key,
        load_rules=rules,
        skip_rejects_over_limit=skip_over,
        label=full_label,
        updated_by=current_actor().name,
    )
    with (
        task._warehouse_mutex,
        task._locks.hold(lock.key, lock.name, 30),
        task.warehouse() as engine,
        engine.connect() as conn,
    ):
        try:
            result = publish(conn, warehouse_dialect(task.config), write, rows)
        except SqlGuardError as error:
            if task._landing_stats is not None:
                task._landing_stats.record(
                    extract_load_rule_counts(error),
                    rejected=0,
                    has_rules=bool(rules),
                    item_key=write.item_key,
                )
            raise
    if task._landing_stats is not None:
        task._landing_stats.record(
            result.load_rule_counts,
            rejected=result.rejected,
            has_rules=result.has_rules,
            item_key=write.item_key,
        )
    return result.landed
