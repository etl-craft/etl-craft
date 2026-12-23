"""Validated parameters for a pipeline trigger; admission belongs to operations."""

from collections.abc import Mapping
from dataclasses import dataclass

from etl_craft.core.enums import Handler, TriggerMode
from etl_craft.core.errors import MetadataError
from etl_craft.core.task_parameter_specs import (
    TRIGGER_MODE_SPEC,
    TRIGGER_PIPELINE_CODE_SPEC,
    TRIGGER_TIMEOUT_MINUTES_SPEC,
    handler_parameter_names,
)
from etl_craft.core.task_parameters import read_enum, read_float, read_str
from etl_craft.core.text import is_metadata_code

PARAMETERS = handler_parameter_names(Handler.RUN_PIPELINE)


@dataclass(frozen=True)
class Trigger:
    """The exact child definition and controller wait policy."""

    pipeline_code: str
    mode: TriggerMode
    timeout_minutes: float | None


def read_trigger(params: Mapping[str, str], *, task: str = "trigger task") -> Trigger:
    """Refuse malformed values before admitting a child or a wait."""
    for name in sorted(PARAMETERS & params.keys()):
        if not isinstance(params[name], str):
            raise MetadataError(
                f"{name}={params[name]!r}; expected a text parameter value; "
                "set the documented value in CFG_TASK_PARAMETERS"
            )
    code = (
        read_str(params, TRIGGER_PIPELINE_CODE_SPEC, task=task, handler=Handler.RUN_PIPELINE) or ""
    )
    if not is_metadata_code(code):
        raise MetadataError(
            f"TRIGGER_PIPELINE_CODE={code!r}; expected an active pipeline code; "
            "set TRIGGER_PIPELINE_CODE to the child's pipeline code"
        )
    mode = read_enum(
        params, TRIGGER_MODE_SPEC, TriggerMode, task=task, handler=Handler.RUN_PIPELINE
    )
    raw = params.get("TRIGGER_TIMEOUT_MINUTES", "NONE")
    if mode == TriggerMode.DETACH and "TRIGGER_TIMEOUT_MINUTES" in params:
        raise MetadataError(
            f"TRIGGER_TIMEOUT_MINUTES={raw!r} with TRIGGER_MODE=DETACH; expected no timeout; "
            "remove TRIGGER_TIMEOUT_MINUTES or use WAIT"
        )
    timeout: float | None = None
    if raw != "NONE":
        timeout = read_float(
            params, TRIGGER_TIMEOUT_MINUTES_SPEC, task=task, handler=Handler.RUN_PIPELINE
        )
        if timeout <= 0:
            raise MetadataError(
                f"TRIGGER_TIMEOUT_MINUTES={raw!r}; expected NONE or a finite positive number; "
                "set a positive duration or NONE"
            )
    return Trigger(code, mode, timeout)
