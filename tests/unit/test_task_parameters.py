"""Unit tests for the typed task-parameter registry and readers."""

from __future__ import annotations

import pytest

from etl_craft.core.enums import Handler, RetryOn, ScriptKind
from etl_craft.core.errors import MetadataError
from etl_craft.core.task_parameter_specs import (
    ALL_SPECS,
    ALLOW_EMPTY_SPEC,
    COMMON_PARAMETER_NAMES,
    COMMON_SPECS,
    FAIL_PIPELINE_IF_FAILED_SPEC,
    FAIL_PIPELINE_IF_NOT_RUN_SPEC,
    POOL_SPEC,
    RETRY_ON_SPEC,
    handler_parameter_names,
)
from etl_craft.core.task_parameters import (
    ParameterSpec,
    ParamType,
    read_bool,
    read_enum,
    read_enum_with_source,
    read_float,
    read_int,
    read_list,
    read_str,
    read_yes_no,
    resolve_default,
)
from etl_craft.handlers.parameters import known_parameters, package_parameters
from etl_craft.handlers.registry import COMMON_PARAMETERS

pytestmark = pytest.mark.unit


def test_registry_uses_handler_enums_and_explicit_per_handler_defaults():
    assert COMMON_PARAMETERS == COMMON_PARAMETER_NAMES
    for spec in ALL_SPECS:
        assert spec.handlers
        assert all(isinstance(h, Handler) for h in spec.handlers)
        assert all(isinstance(h, Handler) for h in spec.handler_defaults)
        assert all(isinstance(h, Handler) for h in spec.handler_allowed)
        assert all(
            isinstance(h, Handler) and isinstance(kind, ScriptKind)
            for h, kind in spec.script_kind_defaults
        )
    assert len(COMMON_SPECS) == len(COMMON_PARAMETER_NAMES)
    assert resolve_default(RETRY_ON_SPEC, Handler.SQL, config_value=RetryOn.TRANSIENT) == (
        RetryOn.TRANSIENT,
        "Orchestration.Retry_on default",
    )
    assert resolve_default(RETRY_ON_SPEC, Handler.SQL_SCRIPT, config_value=RetryOn.TRANSIENT) == (
        RetryOn.NONE,
        "SQL_SCRIPT default",
    )
    assert resolve_default(
        RETRY_ON_SPEC,
        Handler.PYTHON,
        script_kind=ScriptKind.UTILITY,
        config_value=RetryOn.TRANSIENT,
    ) == (RetryOn.NONE, "PYTHON default")
    assert resolve_default(
        RETRY_ON_SPEC,
        Handler.PYTHON,
        script_kind=ScriptKind.INGESTION,
        config_value=RetryOn.TRANSIENT,
    ) == (RetryOn.TRANSIENT, "Orchestration.Retry_on default")


def test_known_and_package_parameters_derive_from_registry():
    from etl_craft.handlers.parameters import parameter_problems

    assert known_parameters(Handler.PYTHON) is None
    for handler in Handler:
        if handler != Handler.PYTHON:
            assert known_parameters(handler) == handler_parameter_names(handler)
    assert package_parameters() == frozenset(spec.name for spec in ALL_SPECS)

    problems = parameter_problems(Handler.SQL, {"ALLOW_EMPT": "true", "RETRY_ONN": "NONE"})
    assert len(problems) == 2
    assert any(
        "ALLOW_EMPT" in p and "SQL" in p and "did you mean: ALLOW_EMPTY" in p for p in problems
    )
    assert any("RETRY_ONN" in p and "SQL" in p and "did you mean: RETRY_ON" in p for p in problems)


def test_read_yes_no_defaults_and_refuses_bad_values():
    assert read_yes_no({}, FAIL_PIPELINE_IF_FAILED_SPEC, task="P.t") is True
    assert read_yes_no({}, FAIL_PIPELINE_IF_NOT_RUN_SPEC, task="P.t") is False
    assert (
        read_yes_no({"FAIL_PIPELINE_IF_FAILED": " n "}, FAIL_PIPELINE_IF_FAILED_SPEC, task="P.t")
        is False
    )
    for bad in ("", "   ", "true", "maybe"):
        with pytest.raises(MetadataError, match=r"P\.t:.*FAIL_PIPELINE_IF_FAILED.*expected Y or N"):
            read_yes_no({"FAIL_PIPELINE_IF_FAILED": bad}, FAIL_PIPELINE_IF_FAILED_SPEC, task="P.t")


def test_read_bool_refuses_blank_and_invalid_values():
    assert read_bool({}, ALLOW_EMPTY_SPEC, task="P.t") is True
    assert read_bool({"ALLOW_EMPTY": " FALSE "}, ALLOW_EMPTY_SPEC, task="P.t") is False
    for bad in ("", "   ", "Y", "1"):
        with pytest.raises(MetadataError, match=r"P\.t:.*ALLOW_EMPTY.*expected true or false"):
            read_bool({"ALLOW_EMPTY": bad}, ALLOW_EMPTY_SPEC, task="P.t")


def test_read_int_and_float_enforce_bounds():
    bounded_int = ParameterSpec[int](
        name="BATCH_SIZE",
        value_type=ParamType.INT,
        handlers=frozenset({Handler.SQL}),
        description="Bounded batch size.",
        default=10,
        min_value=1,
        max_value=100,
    )
    assert read_int({}, bounded_int, task="P.t") == 10
    assert read_int({"BATCH_SIZE": "50"}, bounded_int, task="P.t") == 50
    with pytest.raises(MetadataError, match="below minimum 1"):
        read_int({"BATCH_SIZE": "0"}, bounded_int, task="P.t")
    with pytest.raises(MetadataError, match="exceeds maximum 100"):
        read_int({"BATCH_SIZE": "101"}, bounded_int, task="P.t")
    with pytest.raises(MetadataError, match="not a whole number"):
        read_int({"BATCH_SIZE": "1.5"}, bounded_int, task="P.t")

    bounded_float = ParameterSpec[float](
        name="RETRY_BACKOFF",
        value_type=ParamType.FLOAT,
        handlers=frozenset(Handler),
        description="Backoff.",
        default=2.0,
        min_value=1.0,
        max_value=10.0,
    )
    assert read_float({}, bounded_float, task="P.t") == 2.0
    for bad in ("nan", "inf", "-inf", "abc"):
        with pytest.raises(MetadataError, match="not a finite number"):
            read_float({"RETRY_BACKOFF": bad}, bounded_float, task="P.t")
    with pytest.raises(MetadataError, match="below minimum 1"):
        read_float({"RETRY_BACKOFF": "0.5"}, bounded_float, task="P.t")
    with pytest.raises(MetadataError, match="exceeds maximum 10"):
        read_float({"RETRY_BACKOFF": "11"}, bounded_float, task="P.t")


def test_read_enum_str_and_list_respect_registry_contracts():
    restricted = ParameterSpec[RetryOn](
        name="RETRY_ON",
        value_type=ParamType.ENUM,
        handlers=frozenset(Handler),
        description="Retry policy.",
        default=RetryOn.TRANSIENT,
        handler_defaults={Handler.SQL_SCRIPT: RetryOn.NONE},
        allowed=tuple(RetryOn),
        handler_allowed={Handler.SQL_SCRIPT: (RetryOn.NONE, RetryOn.TRANSIENT)},
    )
    assert (
        read_enum({}, restricted, RetryOn, task="P.s", handler=Handler.SQL_SCRIPT) == RetryOn.NONE
    )
    assert read_enum_with_source(
        {"RETRY_ON": "TRANSIENT"}, restricted, RetryOn, task="P.s", handler=Handler.SQL_SCRIPT
    ) == (RetryOn.TRANSIENT, "CFG_TASK_PARAMETERS.RETRY_ON parameter")
    with pytest.raises(MetadataError, match=r"P\.s:.*RETRY_ON='ANY'.*expected NONE, TRANSIENT"):
        read_enum({"RETRY_ON": "ANY"}, restricted, RetryOn, task="P.s", handler=Handler.SQL_SCRIPT)

    assert read_str({}, POOL_SPEC, task="P.t", config_value="default") == "default"
    assert read_str({"POOL": " gpu "}, POOL_SPEC, task="P.t", config_value="default") == "gpu"

    list_spec = ParameterSpec[tuple[str, ...]](
        name="MODES",
        value_type=ParamType.LIST,
        handlers=frozenset({Handler.SQL}),
        description="Allowed modes.",
        allowed=("A", "B"),
    )
    assert read_list({}, list_spec, task="P.t") == ()
    assert read_list({"MODES": "A|B"}, list_spec, task="P.t") == ("A", "B")
    with pytest.raises(MetadataError, match="is empty"):
        read_list({"MODES": "   "}, list_spec, task="P.t")
    with pytest.raises(MetadataError, match=r"invalid value\(s\) C"):
        read_list({"MODES": "A|C"}, list_spec, task="P.t")
