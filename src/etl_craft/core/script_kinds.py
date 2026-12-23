"""The Python task's required contract, shared by validation and execution."""

from collections.abc import Mapping

from etl_craft.core.enums import Handler, ScriptKind
from etl_craft.core.errors import HandlerError
from etl_craft.core.task_parameter_specs import SCRIPT_KIND_SPEC
from etl_craft.core.task_parameters import read_enum


def script_kind(params: Mapping[str, str], task: str) -> ScriptKind:
    """Refuse an absent or unsupported kind before running user code."""
    return read_enum(params, SCRIPT_KIND_SPEC, ScriptKind, task=task, handler=Handler.PYTHON)


def reported_count(value: object, kind: ScriptKind, name: str) -> int | None:
    """Distinguish unmeasured utilities from measured zero, including inside fan-out."""
    if kind == ScriptKind.UTILITY and value is None:
        return None
    if type(value) is not int or value < 0:
        raise HandlerError(
            f"{name} returned row_count={value!r}; it must be a whole number, 0 or more; "
            f"SCRIPT_KIND={kind}; return row_count"
        )
    return value
