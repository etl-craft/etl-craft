"""Typed task-parameter specifications and shared readers for handlers, validate and catalog."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeVar

from etl_craft.core.enums import Handler, RetryOn, enum_value
from etl_craft.core.errors import EtlCraftError, MetadataError
from etl_craft.core.text import pipe_list

E = TypeVar("E", bound=StrEnum)
ALL_HANDLERS = frozenset(Handler)


class ParamType(StrEnum):
    """Supported scalar and list value types for declared task parameters."""

    BOOL = "bool"
    YES_NO = "yes_no"
    INT = "int"
    FLOAT = "float"
    ENUM = "enum"
    LIST = "list"
    STRING = "string"


@dataclass(frozen=True)
class ParameterSpec:
    """Declarative contract for one task parameter, with optional per-handler overrides."""

    name: str
    value_type: ParamType
    handlers: frozenset[Handler]
    description: str
    default: object = None
    handler_defaults: Mapping[Handler, object] = field(default_factory=dict)
    allowed: tuple[str, ...] = ()
    handler_allowed: Mapping[Handler, tuple[str, ...]] = field(default_factory=dict)
    min_value: float | None = None
    max_value: float | None = None

    def default_for(self, handler: Handler | None = None) -> object:
        """Return the effective default for ``handler`` (or the base default)."""
        if handler is not None and handler in self.handler_defaults:
            return self.handler_defaults[handler]
        return self.default

    def allowed_for(self, handler: Handler | None = None) -> tuple[str, ...]:
        """Return the allowed values for ``handler`` (or the base allowed set)."""
        if handler is not None and handler in self.handler_allowed:
            return self.handler_allowed[handler]
        return self.allowed


COMMON_SPECS: dict[str, ParameterSpec] = {
    spec.name: spec
    for spec in (
        ParameterSpec(
            name="POOL",
            value_type=ParamType.STRING,
            handlers=ALL_HANDLERS,
            description="Target agent pool name for task placement.",
        ),
        ParameterSpec(
            name="CPU_REQUEST",
            value_type=ParamType.FLOAT,
            handlers=ALL_HANDLERS,
            description="Requested CPU cores for task placement.",
            min_value=0,
        ),
        ParameterSpec(
            name="MEMORY_REQUEST_MB",
            value_type=ParamType.INT,
            handlers=ALL_HANDLERS,
            description="Requested memory in MiB for task placement.",
            min_value=1,
        ),
        ParameterSpec(
            name="TASK_TIMEOUT_SECONDS",
            value_type=ParamType.INT,
            handlers=ALL_HANDLERS,
            description="Per-attempt time limit in seconds (0 disables the limit).",
            default=0,
            min_value=0,
        ),
        ParameterSpec(
            name="DOCUMENTATION",
            value_type=ParamType.STRING,
            handlers=ALL_HANDLERS,
            description="Human-readable task documentation shown in the catalog.",
        ),
        ParameterSpec(
            name="FAIL_PIPELINE_IF_FAILED",
            value_type=ParamType.YES_NO,
            handlers=ALL_HANDLERS,
            description="Whether a task failure fails the containing pipeline run.",
            default=True,
            allowed=("Y", "N"),
        ),
        ParameterSpec(
            name="FAIL_PIPELINE_IF_NOT_RUN",
            value_type=ParamType.YES_NO,
            handlers=ALL_HANDLERS,
            description="Whether a skipped task fails the containing pipeline run.",
            default=False,
            allowed=("Y", "N"),
        ),
        ParameterSpec(
            name="RETRIES",
            value_type=ParamType.INT,
            handlers=ALL_HANDLERS,
            description="Maximum automatic retry attempts after a retryable failure.",
            default=0,
            min_value=0,
        ),
        ParameterSpec(
            name="RETRY_DELAY_SECONDS",
            value_type=ParamType.INT,
            handlers=ALL_HANDLERS,
            description="Initial delay in seconds before the first automatic retry.",
            default=60,
            min_value=0,
        ),
        ParameterSpec(
            name="RETRY_BACKOFF",
            value_type=ParamType.FLOAT,
            handlers=ALL_HANDLERS,
            description="Exponential backoff multiplier applied between automatic retries.",
            default=2.0,
            min_value=1.0,
        ),
        ParameterSpec(
            name="RETRY_ON",
            value_type=ParamType.ENUM,
            handlers=ALL_HANDLERS,
            description="Failure-class policy governing automatic retries.",
            default=RetryOn.TRANSIENT,
            handler_defaults={Handler.SQL_SCRIPT: RetryOn.NONE},
            allowed=tuple(RetryOn),
        ),
    )
}
"""Specifications for task parameters accepted by every handler."""

COMMON_PARAMETER_NAMES: frozenset[str] = frozenset(COMMON_SPECS)


@dataclass(frozen=True)
class ReadContext:
    """Caller context for parameter diagnostics and handler-specific overrides."""

    task: str = ""
    handler: Handler | None = None
    error_type: type[EtlCraftError] = MetadataError


DEFAULT_READ_CONTEXT = ReadContext()


def resolve_spec(spec: ParameterSpec | str) -> ParameterSpec:
    """Look up a registered specification by name, or return an explicit ``ParameterSpec``."""
    if isinstance(spec, ParameterSpec):
        return spec
    found = COMMON_SPECS.get(spec)
    if found is None:
        raise MetadataError(
            f"CFG_TASK_PARAMETERS.{spec}: no parameter specification is registered; "
            "declare it in core.task_parameters before reading it"
        )
    return found


def _prefix(name: str, task: str) -> str:
    return f"{task}: CFG_TASK_PARAMETERS.{name}" if task else f"CFG_TASK_PARAMETERS.{name}"


def _remedy(name: str) -> str:
    return f"correct {name} in task_parameters.csv and deploy"


def read_yes_no(
    params: Mapping[str, str],
    spec: ParameterSpec | str,
    *,
    task: str = "",
    handler: Handler | None = None,
    default: bool | None = None,
    error_type: type[EtlCraftError] = MetadataError,
) -> bool:
    """Read a ``Y``/``N`` parameter; absent keys use the spec or caller default."""
    resolved = resolve_spec(spec)
    raw = params.get(resolved.name)
    if raw is None:
        fallback = resolved.default_for(handler) if default is None else default
        return bool(fallback)
    cleaned = raw.strip().upper()
    if cleaned not in {"Y", "N"}:
        raise error_type(
            f"{_prefix(resolved.name, task)}={raw!r}; expected Y or N; {_remedy(resolved.name)}"
        )
    return cleaned == "Y"


def read_bool(
    params: Mapping[str, str],
    spec: ParameterSpec | str,
    *,
    task: str = "",
    handler: Handler | None = None,
    default: bool | None = None,
    error_type: type[EtlCraftError] = MetadataError,
) -> bool:
    """Read a ``true``/``false`` parameter; blank values are refused rather than defaulted."""
    resolved = resolve_spec(spec)
    raw = params.get(resolved.name)
    if raw is None:
        fallback = resolved.default_for(handler) if default is None else default
        return bool(fallback)
    cleaned = raw.strip().lower()
    if cleaned not in {"true", "false"}:
        raise error_type(
            f"{_prefix(resolved.name, task)}={raw!r}; expected true or false; "
            f"{_remedy(resolved.name)}"
        )
    return cleaned == "true"


def read_int(
    params: Mapping[str, str],
    spec: ParameterSpec | str,
    *,
    task: str = "",
    handler: Handler | None = None,
    default: int | None = None,
    error_type: type[EtlCraftError] = MetadataError,
) -> int:
    """Read a whole-number parameter and enforce its declared min/max bounds."""
    resolved = resolve_spec(spec)
    raw = params.get(resolved.name)
    if raw is None:
        fallback = resolved.default_for(handler) if default is None else default
        if fallback is None:
            raise error_type(
                f"{_prefix(resolved.name, task)} is missing; expected a whole number; "
                f"{_remedy(resolved.name)}"
            )
        assert isinstance(fallback, int)
        return fallback
    try:
        value = int(raw.strip())
    except ValueError as error:
        raise error_type(
            f"{_prefix(resolved.name, task)}={raw!r} is not a whole number; "
            f"expected an integer; {_remedy(resolved.name)}"
        ) from error
    if resolved.min_value is not None and value < resolved.min_value:
        if resolved.min_value == 0:
            raise error_type(
                f"{_prefix(resolved.name, task)}={raw!r} must not be negative; "
                f"expected a whole number, 0 or more; {_remedy(resolved.name)}"
            )
        raise error_type(
            f"{_prefix(resolved.name, task)}={raw!r} is below minimum {resolved.min_value:g}; "
            f"expected a whole number >= {resolved.min_value:g}; {_remedy(resolved.name)}"
        )
    if resolved.max_value is not None and value > resolved.max_value:
        raise error_type(
            f"{_prefix(resolved.name, task)}={raw!r} exceeds maximum {resolved.max_value:g}; "
            f"expected a whole number <= {resolved.max_value:g}; {_remedy(resolved.name)}"
        )
    return value


def read_float(
    params: Mapping[str, str],
    spec: ParameterSpec | str,
    *,
    task: str = "",
    handler: Handler | None = None,
    default: float | None = None,
    error_type: type[EtlCraftError] = MetadataError,
) -> float:
    """Read a finite numeric parameter and enforce its declared min/max bounds."""
    resolved = resolve_spec(spec)
    raw = params.get(resolved.name)
    if raw is None:
        fallback = resolved.default_for(handler) if default is None else default
        if fallback is None:
            raise error_type(
                f"{_prefix(resolved.name, task)} is missing; expected a finite number; "
                f"{_remedy(resolved.name)}"
            )
        assert isinstance(fallback, (int, float))
        return float(fallback)
    try:
        value = float(raw.strip())
    except ValueError as error:
        raise error_type(
            f"{_prefix(resolved.name, task)}={raw!r} is not a finite number; "
            f"expected a finite number; {_remedy(resolved.name)}"
        ) from error
    if not math.isfinite(value):
        raise error_type(
            f"{_prefix(resolved.name, task)}={raw!r} is not a finite number; "
            f"expected a finite number; {_remedy(resolved.name)}"
        )
    if resolved.min_value is not None and value < resolved.min_value:
        raise error_type(
            f"{_prefix(resolved.name, task)}={raw!r} is below minimum {resolved.min_value:g}; "
            f"expected a finite number >= {resolved.min_value:g}; {_remedy(resolved.name)}"
        )
    if resolved.max_value is not None and value > resolved.max_value:
        raise error_type(
            f"{_prefix(resolved.name, task)}={raw!r} exceeds maximum {resolved.max_value:g}; "
            f"expected a finite number <= {resolved.max_value:g}; {_remedy(resolved.name)}"
        )
    return value


def read_enum(
    params: Mapping[str, str],
    spec: ParameterSpec | str,
    enum_type: type[E],
    *,
    default: E | None = None,
    context: ReadContext = DEFAULT_READ_CONTEXT,
) -> E:
    """Read an enum parameter, enforcing any handler-specific allowed subset."""
    resolved = resolve_spec(spec)
    raw = params.get(resolved.name)
    if raw is None:
        fallback = resolved.default_for(context.handler) if default is None else default
        if fallback is None:
            allowed = resolved.allowed_for(context.handler) or tuple(enum_type)
            raise context.error_type(
                f"{_prefix(resolved.name, context.task)} is missing; "
                f"expected {', '.join(allowed)}; {_remedy(resolved.name)}"
            )
        assert isinstance(fallback, str)
        return enum_type(fallback)
    allowed = resolved.allowed_for(context.handler) or tuple(enum_type)
    error = context.error_type(
        f"{_prefix(resolved.name, context.task)}={raw!r}; expected {', '.join(allowed)}; "
        f"{_remedy(resolved.name)}"
    )
    member = enum_value(enum_type, raw, error)
    if member.value not in allowed:
        raise error
    return member


def read_list(
    params: Mapping[str, str],
    spec: ParameterSpec | str,
    *,
    task: str = "",
    handler: Handler | None = None,
    error_type: type[EtlCraftError] = MetadataError,
) -> tuple[str, ...]:
    """Read a ``|``-separated list parameter, checking allowed values when declared."""
    resolved = resolve_spec(spec)
    raw = params.get(resolved.name)
    if raw is None:
        fallback = resolved.default_for(handler)
        if isinstance(fallback, tuple):
            return tuple(str(item) for item in fallback)
        return ()
    if not raw.strip():
        raise error_type(
            f"{_prefix(resolved.name, task)}={raw!r} is empty; expected one or more "
            f"`|`-separated values; {_remedy(resolved.name)}"
        )
    items = tuple(pipe_list(raw))
    allowed = resolved.allowed_for(handler)
    if allowed:
        bad = [item for item in items if item not in allowed]
        if bad:
            raise error_type(
                f"{_prefix(resolved.name, task)}={raw!r} contains invalid value(s) "
                f"{', '.join(bad)}; expected values from {', '.join(allowed)}; "
                f"{_remedy(resolved.name)}"
            )
    return items
