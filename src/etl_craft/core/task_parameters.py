"""Typed task-parameter specifications and shared readers for handlers, validate and catalog."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Generic, TypeVar

from etl_craft.core.enums import Handler, ScriptKind, enum_value
from etl_craft.core.errors import MetadataError
from etl_craft.core.text import pipe_list

T = TypeVar("T", covariant=True)
TValue = TypeVar("TValue")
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
class ParameterSpec(Generic[T]):
    """Declarative contract for one task parameter, with explicit per-handler overrides."""

    name: str
    value_type: ParamType
    handlers: frozenset[Handler]
    description: str
    default: T | None = None
    handler_defaults: Mapping[Handler, T] = field(default_factory=dict)
    script_kind_defaults: Mapping[tuple[Handler, ScriptKind], T] = field(default_factory=dict)
    config_default: str | None = None
    allowed: tuple[str, ...] = ()
    handler_allowed: Mapping[Handler, tuple[str, ...]] = field(default_factory=dict)
    min_value: float | None = None
    max_value: float | None = None

    def default_for(
        self,
        handler: Handler | None = None,
        *,
        script_kind: ScriptKind | None = None,
    ) -> tuple[T | None, str]:
        """Return ``(value, source)`` for ``handler`` and optional ``script_kind``."""
        if handler is not None and script_kind is not None:
            key = (handler, script_kind)
            if key in self.script_kind_defaults:
                return self.script_kind_defaults[key], f"{handler} default"
        if handler is not None and handler in self.handler_defaults:
            return self.handler_defaults[handler], f"{handler} default"
        if self.config_default is not None:
            return self.default, f"{self.config_default} default"
        return self.default, f"{self.name} default"

    def allowed_for(self, handler: Handler | None = None) -> tuple[str, ...]:
        """Return the allowed values for ``handler`` (or the base allowed set)."""
        if handler is not None and handler in self.handler_allowed:
            return self.handler_allowed[handler]
        return self.allowed


def resolve_default(
    spec: ParameterSpec[TValue],
    handler: Handler | None = None,
    *,
    script_kind: ScriptKind | None = None,
    config_value: TValue | None = None,
) -> tuple[TValue | None, str]:
    """Resolve ``(value, source)``, applying ``config_value`` when no handler override applies."""
    value, source = spec.default_for(handler, script_kind=script_kind)
    if value is None and spec.config_default is not None:
        return config_value, source
    return value, source


def _prefix(name: str, task: str) -> str:
    return f"{task}: CFG_TASK_PARAMETERS.{name}"


def _remedy(name: str) -> str:
    return f"correct {name} in task_parameters.csv and deploy"


def read_yes_no(
    params: Mapping[str, str],
    spec: ParameterSpec[bool],
    *,
    task: str,
    handler: Handler | None = None,
) -> bool:
    """Read a ``Y``/``N`` parameter; absent keys use the spec default."""
    raw = params.get(spec.name)
    if raw is None:
        fallback, _ = spec.default_for(handler)
        return bool(fallback)
    cleaned = raw.strip().upper()
    if cleaned not in {"Y", "N"}:
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r}; expected Y or N; {_remedy(spec.name)}"
        )
    return cleaned == "Y"


def read_bool(
    params: Mapping[str, str],
    spec: ParameterSpec[bool],
    *,
    task: str,
    handler: Handler | None = None,
) -> bool:
    """Read a ``true``/``false`` parameter; blank values are refused rather than defaulted."""
    raw = params.get(spec.name)
    if raw is None:
        fallback, _ = spec.default_for(handler)
        return bool(fallback)
    cleaned = raw.strip().lower()
    if cleaned not in {"true", "false"}:
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r}; expected true or false; {_remedy(spec.name)}"
        )
    return cleaned == "true"


def read_int(
    params: Mapping[str, str],
    spec: ParameterSpec[int],
    *,
    task: str,
    handler: Handler | None = None,
    config_value: int | None = None,
) -> int:
    """Read a whole-number parameter and enforce its declared min/max bounds."""
    raw = params.get(spec.name)
    if raw is None:
        fallback, _ = spec.default_for(handler)
        resolved = config_value if config_value is not None else fallback
        if resolved is None:
            raise MetadataError(
                f"{_prefix(spec.name, task)} is missing; expected a whole number; "
                f"{_remedy(spec.name)}"
            )
        return resolved
    text = raw.strip()
    if not text or not text.isascii():
        expected = "a positive whole number" if spec.min_value == 1 else "an integer"
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r} is not a whole number; "
            f"expected {expected}; {_remedy(spec.name)}"
        )
    try:
        value = int(text)
    except ValueError as error:
        expected = "a positive whole number" if spec.min_value == 1 else "an integer"
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r} is not a whole number; "
            f"expected {expected}; {_remedy(spec.name)}"
        ) from error
    if spec.min_value is not None and value < spec.min_value:
        if spec.min_value == 0:
            raise MetadataError(
                f"{_prefix(spec.name, task)}={raw!r} must not be negative; "
                f"expected a whole number, 0 or more; {_remedy(spec.name)}"
            )
        if spec.min_value == 1:
            raise MetadataError(
                f"{_prefix(spec.name, task)}={raw!r} is below minimum 1; "
                f"expected a positive whole number; {_remedy(spec.name)}"
            )
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r} is below minimum {spec.min_value:g}; "
            f"expected a whole number >= {spec.min_value:g}; {_remedy(spec.name)}"
        )
    if spec.max_value is not None and value > spec.max_value:
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r} exceeds maximum {spec.max_value:g}; "
            f"expected a whole number <= {spec.max_value:g}; {_remedy(spec.name)}"
        )
    return value


def read_float(
    params: Mapping[str, str],
    spec: ParameterSpec[float],
    *,
    task: str,
    handler: Handler | None = None,
    config_value: float | None = None,
) -> float:
    """Read a finite numeric parameter and enforce its declared min/max bounds."""
    raw = params.get(spec.name)
    if raw is None:
        fallback, _ = spec.default_for(handler)
        resolved = config_value if config_value is not None else fallback
        if resolved is None:
            raise MetadataError(
                f"{_prefix(spec.name, task)} is missing; expected a finite number; "
                f"{_remedy(spec.name)}"
            )
        return resolved
    try:
        value = float(raw.strip())
    except ValueError as error:
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r} is not a finite number; "
            f"expected a finite number; {_remedy(spec.name)}"
        ) from error
    if not math.isfinite(value):
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r} is not a finite number; "
            f"expected a finite number; {_remedy(spec.name)}"
        )
    if spec.min_value is not None and value < spec.min_value:
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r} is below minimum {spec.min_value:g}; "
            f"expected a finite number >= {spec.min_value:g}; {_remedy(spec.name)}"
        )
    if spec.max_value is not None and value > spec.max_value:
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r} exceeds maximum {spec.max_value:g}; "
            f"expected a finite number <= {spec.max_value:g}; {_remedy(spec.name)}"
        )
    return value


def read_enum(
    params: Mapping[str, str],
    spec: ParameterSpec[E],
    enum_type: type[E],
    *,
    task: str,
    handler: Handler | None = None,
) -> E:
    """Read an enum parameter, enforcing any handler-specific allowed subset."""
    value, _ = read_enum_with_source(params, spec, enum_type, task=task, handler=handler)
    return value


def read_enum_with_source(
    params: Mapping[str, str],
    spec: ParameterSpec[E],
    enum_type: type[E],
    *,
    task: str,
    handler: Handler | None = None,
    default: tuple[E | None, str] | None = None,
) -> tuple[E, str]:
    """Read an enum parameter and return ``(value, source)`` from the registry contract."""
    raw = params.get(spec.name)
    allowed = spec.allowed_for(handler) or tuple(enum_type)
    if raw is None:
        resolved, source = default if default is not None else spec.default_for(handler)
        if resolved is None:
            raise MetadataError(
                f"{_prefix(spec.name, task)}=None; expected {', '.join(allowed)}; "
                f"{_remedy(spec.name)}"
            )
        return resolved, source
    error = MetadataError(
        f"{_prefix(spec.name, task)}={raw!r}; expected {', '.join(allowed)}; {_remedy(spec.name)}"
    )
    member = enum_value(enum_type, raw, error)
    if member.value not in allowed:
        raise error
    return member, f"CFG_TASK_PARAMETERS.{spec.name} parameter"


def read_str(
    params: Mapping[str, str],
    spec: ParameterSpec[str],
    *,
    task: str,
    handler: Handler | None = None,
    config_value: str | None = None,
) -> str | None:
    """Read a text parameter; returns the trimmed value, or the declared default when absent."""
    raw = params.get(spec.name)
    if raw is None:
        fallback, _ = spec.default_for(handler)
        return fallback if fallback is not None else config_value
    if not isinstance(raw, str):
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r}; expected text; {_remedy(spec.name)}"
        )
    return raw.strip()


def read_list(
    params: Mapping[str, str],
    spec: ParameterSpec[tuple[str, ...]],
    *,
    task: str,
    handler: Handler | None = None,
) -> tuple[str, ...]:
    """Read a ``|``-separated list parameter, checking allowed values when declared."""
    raw = params.get(spec.name)
    if raw is None:
        fallback, _ = spec.default_for(handler)
        return fallback or ()
    if not raw.strip():
        raise MetadataError(
            f"{_prefix(spec.name, task)}={raw!r} is empty; expected one or more "
            f"`|`-separated values; {_remedy(spec.name)}"
        )
    items = tuple(pipe_list(raw))
    allowed = spec.allowed_for(handler)
    if allowed:
        bad = [item for item in items if item not in allowed]
        if bad:
            raise MetadataError(
                f"{_prefix(spec.name, task)}={raw!r} contains invalid value(s) "
                f"{', '.join(bad)}; expected values from {', '.join(allowed)}; "
                f"{_remedy(spec.name)}"
            )
    return items
