"""Closed values for project config files beyond the per-table CSV columns."""

from enum import StrEnum


class RenameKind(StrEnum):
    """What a ``config/renames.csv`` row renames."""

    PIPELINE = "PIPELINE"
    TASK = "TASK"


class RenameStatus(StrEnum):
    """What a deploy did, or in a plan would do, with one declared rename."""

    APPLIED = "APPLIED"
    ALREADY_APPLIED = "ALREADY_APPLIED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class PublishedPart(StrEnum):
    """Which part of a project a bundle publication changed."""

    BOTH = "BOTH"
    CODE = "CODE"
    CONNECTOR = "CONNECTOR"
