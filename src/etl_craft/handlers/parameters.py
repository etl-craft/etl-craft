"""Accepted built-in task parameters, shared by validation and execution."""

import importlib
from collections.abc import Mapping

from etl_craft.core.compatibility import input_refusal
from etl_craft.core.enums import Handler, InputKind
from etl_craft.core.errors import MetadataError
from etl_craft.core.task_parameter_specs import (
    FAIL_PIPELINE_IF_FAILED_SPEC,
    FAIL_PIPELINE_IF_NOT_RUN_SPEC,
    all_parameter_names,
    handler_parameter_names,
)
from etl_craft.core.task_parameters import read_yes_no
from etl_craft.core.text import suggest
from etl_craft.handlers.registry import COMMON_PARAMETERS, HANDLERS


def known_parameters(handler: str) -> frozenset[str] | None:
    """Return the handler-specific parameter names; Python scripts own their argument names."""
    resolved = Handler(handler)
    if resolved == Handler.PYTHON:
        return None
    target = HANDLERS.get(resolved)
    if target is not None and not target.startswith("etl_craft.handlers."):
        module = target.split(":", 1)[0]
        return frozenset(getattr(importlib.import_module(module), "PARAMETERS", ()))
    return handler_parameter_names(resolved)


def package_parameters() -> frozenset[str]:
    """Every parameter name etl-craft itself defines, across all handlers."""
    return all_parameter_names()


def parameter_problems(handler: str, params: Mapping[str, str]) -> list[str]:
    """Refuse unknown inputs to built-in handlers without constraining team scripts."""
    known = known_parameters(handler)
    if known is None:
        return [input_refusal(InputKind.PARAMETER, "SECRETS")] if "SECRETS" in params else []
    valid = sorted(known | COMMON_PARAMETERS)
    problems = []
    for name in sorted(params.keys() - known - COMMON_PARAMETERS):
        base = input_refusal(InputKind.PARAMETER, name)
        hints = suggest(name.upper(), valid)
        hint = f"; did you mean: {', '.join(hints)}?" if hints else ""
        problems.append(f"{base} for {handler}{hint}")
    return problems


def require_task_parameters(handler: str, params: Mapping[str, str]) -> None:
    """Refuse before either a local or remote handler executes."""
    problems = parameter_problems(handler, params)
    if problems:
        raise MetadataError(f"{handler} task parameters: " + "; ".join(problems))


def pipeline_fail_options(params: Mapping[str, str], *, task: str) -> tuple[bool, bool]:
    """Whether a failure or condition skip should fail the containing pipeline."""
    return (
        read_yes_no(params, FAIL_PIPELINE_IF_FAILED_SPEC, task=task),
        read_yes_no(params, FAIL_PIPELINE_IF_NOT_RUN_SPEC, task=task),
    )
