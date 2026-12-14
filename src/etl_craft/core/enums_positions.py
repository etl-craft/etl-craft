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
