"""When a pipeline commits its source positions, and which runs' rows its tasks read."""

from enum import StrEnum


class CommitPositions(StrEnum):
    """``CFG_PIPELINES.COMMIT_POSITIONS``: commit at each task's success, or with the run's."""

    TASK = "TASK"
    RUN = "RUN"


class RunFilter(StrEnum):
    """``PIPELINE_RUN_ID_FILTER``: which runs' rows a SQL task reads or a rules task checks."""

    THIS_RUN = "true"
    SINCE_LAST_SUCCESS = "SINCE_LAST_SUCCESS"
    """This run, and every earlier run of the pipeline since the last successful one."""
    NONE = "false"


class HeldPositionKind(StrEnum):
    """What an ``AUD_HELD_POSITIONS`` row holds until its run ends ``SUCCESS`` or ``SKIPPED``."""

    OFFSET = "OFFSET"
    EVENT_KEY = "EVENT_KEY"
    EVENT_FILE = "EVENT_FILE"


class HeldPositionsState(StrEnum):
    """Where a run's held positions stand, from its status."""

    HELD = "HELD"
    """The run has not ended: they commit when it ends ``SUCCESS`` or ``SKIPPED``."""
    COMMITTED = "COMMITTED"
    """The run ended ``SUCCESS`` or ``SKIPPED``, and its ending committed them."""
    NOT_COMMITTED = "NOT_COMMITTED"
    """The run ended ``FAILED`` or ``CANCELLED``: the next run reads the same range again."""
