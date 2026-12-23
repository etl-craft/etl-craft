"""Task resource requests and agent capacity share the same measured sizing estimates."""

import math
from collections.abc import Mapping
from dataclasses import dataclass

from etl_craft.core.enums import Handler, SlotKind
from etl_craft.core.resources import MIB, TASK_COST
from etl_craft.core.task_parameter_specs import CPU_REQUEST_SPEC, MEMORY_REQUEST_MB_SPEC
from etl_craft.core.task_parameters import read_int


@dataclass(frozen=True)
class ResourceRequest:
    """CPU cores and memory megabytes reserved for a whole task attempt."""

    cpu: float
    memory_mb: int


def resource_request(handler: str, parameters: Mapping[str, str], task: str) -> ResourceRequest:
    """Resolve defaults and refuse malformed requests before creating a task run."""
    kind = slot_kind(handler)
    default_cpu, default_memory = TASK_COST[kind]
    cpu: float = (
        read_int(parameters, CPU_REQUEST_SPEC, task=task)
        if "CPU_REQUEST" in parameters
        else default_cpu
    )
    memory_mb = read_int(
        parameters,
        MEMORY_REQUEST_MB_SPEC,
        task=task,
        config_value=math.ceil(default_memory / MIB),
    )
    return ResourceRequest(cpu, memory_mb)


def slot_kind(handler: str) -> SlotKind:
    """Classify validation scripts with Python work, without consuming a warehouse slot."""
    return (
        SlotKind.PYTHON
        if handler in {Handler.PYTHON, Handler.FILE_VALIDATION}
        else SlotKind.WAREHOUSE
    )
