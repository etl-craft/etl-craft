"""When a pipeline commits the source positions its tasks read up to."""

from enum import StrEnum


class CommitPositions(StrEnum):
    """``CFG_PIPELINES.COMMIT_POSITIONS``: commit at each task's success, or with the run's."""

    TASK = "TASK"
    RUN = "RUN"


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
