"""Unit tests for the typed task-parameter registry and readers."""

from __future__ import annotations

import pytest

from etl_craft.core.enums import Handler, RetryOn
from etl_craft.core.errors import HandlerError, MetadataError
from etl_craft.core.task_parameters import (
    COMMON_PARAMETER_NAMES,
    COMMON_SPECS,
    ParameterSpec,
    ParamType,
    ReadContext,
    read_bool,
    read_enum,
    read_float,
    read_int,
    read_list,
    read_yes_no,
)
from etl_craft.handlers.registry import COMMON_PARAMETERS

pytestmark = pytest.mark.unit


def test_common_registry_uses_handler_enums_and_per_handler_defaults():
    assert COMMON_PARAMETERS == COMMON_PARAMETER_NAMES
    for spec in COMMON_SPECS.values():
        assert spec.handlers
        assert all(isinstance(h, Handler) for h in spec.handlers)
        assert all(isinstance(h, Handler) for h in spec.handler_defaults)
        assert all(isinstance(h, Handler) for h in spec.handler_allowed)
    retry_on = COMMON_SPECS["RETRY_ON"]
    assert retry_on.default_for(Handler.SQL) == RetryOn.TRANSIENT
    assert retry_on.default_for(Handler.SQL_SCRIPT) == RetryOn.NONE


def test_read_yes_no_defaults_and_refuses_bad_values():
    assert read_yes_no({}, "FAIL_PIPELINE_IF_FAILED") is True
    assert read_yes_no({}, "FAIL_PIPELINE_IF_NOT_RUN") is False
    assert read_yes_no({"FAIL_PIPELINE_IF_FAILED": " n "}, "FAIL_PIPELINE_IF_FAILED") is False
    for bad in ("", "   ", "true", "maybe"):
        with pytest.raises(MetadataError, match=r"P\.t:.*FAIL_PIPELINE_IF_FAILED.*expected Y or N"):
            read_yes_no({"FAIL_PIPELINE_IF_FAILED": bad}, "FAIL_PIPELINE_IF_FAILED", task="P.t")


def test_read_bool_refuses_blank_and_invalid_values():
    spec = ParameterSpec(
        name="ALLOW_EMPTY",
        value_type=ParamType.BOOL,
        handlers=frozenset({Handler.SQL}),
        description="Allow empty source.",
        default=False,
        allowed=("true", "false"),
    )
    assert read_bool({}, spec) is False
    assert read_bool({"ALLOW_EMPTY": " TRUE "}, spec) is True
    for bad in ("", "   ", "Y", "1"):
        with pytest.raises(MetadataError, match=r"P\.t:.*ALLOW_EMPTY.*expected true or false"):
            read_bool({"ALLOW_EMPTY": bad}, spec, task="P.t")


def test_read_int_and_float_enforce_bounds():
    bounded_int = ParameterSpec(
        name="BATCH_SIZE",
        value_type=ParamType.INT,
        handlers=frozenset({Handler.SQL}),
        description="Bounded batch size.",
        default=10,
        min_value=1,
        max_value=100,
    )
    assert read_int({}, bounded_int) == 10
    assert read_int({"BATCH_SIZE": "50"}, bounded_int) == 50
    with pytest.raises(MetadataError, match="below minimum 1"):
        read_int({"BATCH_SIZE": "0"}, bounded_int, task="P.t")
    with pytest.raises(MetadataError, match="exceeds maximum 100"):
        read_int({"BATCH_SIZE": "101"}, bounded_int, task="P.t")
    with pytest.raises(HandlerError, match="not a whole number"):
        read_int({"BATCH_SIZE": "1.5"}, bounded_int, task="P.t", error_type=HandlerError)

    bounded_float = ParameterSpec(
        name="RETRY_BACKOFF",
        value_type=ParamType.FLOAT,
        handlers=frozenset(Handler),
        description="Backoff.",
        default=2.0,
        min_value=1.0,
        max_value=10.0,
    )
    assert read_float({}, bounded_float) == 2.0
    for bad in ("nan", "inf", "-inf", "abc"):
        with pytest.raises(MetadataError, match="not a finite number"):
            read_float({"RETRY_BACKOFF": bad}, bounded_float, task="P.t")
    with pytest.raises(MetadataError, match="below minimum 1"):
        read_float({"RETRY_BACKOFF": "0.5"}, bounded_float, task="P.t")
    with pytest.raises(MetadataError, match="exceeds maximum 10"):
        read_float({"RETRY_BACKOFF": "11"}, bounded_float, task="P.t")


def test_read_enum_and_list_respect_per_handler_allowed_sets():
    restricted = ParameterSpec(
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
        read_enum({}, restricted, RetryOn, context=ReadContext(handler=Handler.SQL_SCRIPT))
        == RetryOn.NONE
    )
    with pytest.raises(MetadataError, match=r"P\.s:.*RETRY_ON='ANY'.*expected NONE, TRANSIENT"):
        read_enum(
            {"RETRY_ON": "ANY"},
            restricted,
            RetryOn,
            context=ReadContext(task="P.s", handler=Handler.SQL_SCRIPT),
        )

    list_spec = ParameterSpec(
        name="MODES",
        value_type=ParamType.LIST,
        handlers=frozenset({Handler.SQL}),
        description="Allowed modes.",
        allowed=("A", "B"),
    )
    assert read_list({}, list_spec) == ()
    assert read_list({"MODES": "A|B"}, list_spec) == ("A", "B")
    with pytest.raises(MetadataError, match="is empty"):
        read_list({"MODES": "   "}, list_spec, task="P.t")
    with pytest.raises(MetadataError, match=r"invalid value\(s\) C"):
        read_list({"MODES": "A|C"}, list_spec, task="P.t")
