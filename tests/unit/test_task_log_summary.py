"""The closing line of a successful task's log lists the counts the task recorded."""

import logging

import pytest

from etl_craft.handlers import task_log
from etl_craft.handlers.registry import HandlerResult

pytestmark = pytest.mark.unit


def test_unknown_counts_are_left_out_rather_than_printed_as_none(caplog):
    with caplog.at_level(logging.INFO, logger="etl_craft.handlers.task_log"):
        task_log.succeeded(HandlerResult(insert_count=1200, update_count=0))
    line = caplog.records[-1].getMessage()
    assert line.endswith(": inserted 1,200, updated 0")
    assert "None" not in line and "source" not in line
