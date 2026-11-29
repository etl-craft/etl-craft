"""Closed values for the Operations Monitor.

Split from ``core.enums`` by concern; the same rules apply to every closed set here.
"""

from __future__ import annotations

from enum import StrEnum

from etl_craft.core.enums import RunStatus


class MonitorBucket(StrEnum):
    """Where a Monitor row is counted; a row is counted once, in the first that applies."""

    FAILING = "FAILING"
    LATE = "LATE"
    WAITING = "WAITING"
    RUNNING = "RUNNING"


class MonitorFacet(StrEnum):
    """Why a Monitor row is in its bucket."""

    FAILED = RunStatus.FAILED.value
    MISSED_START = "MISSED_START"
    QUEUED_LATE = "QUEUED_LATE"
    SLA_OVERDUE = "SLA_OVERDUE"
    SLA_BREACHED = "SLA_BREACHED"
    COVERAGE_UNAVAILABLE = "COVERAGE_UNAVAILABLE"
    QUEUED = RunStatus.QUEUED.value
    WAITING = "WAITING"
    RUNNING = "RUNNING"
