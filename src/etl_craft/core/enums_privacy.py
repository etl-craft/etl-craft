"""Closed values for project privacy history and erasure."""

from enum import StrEnum


class PrivacyDomain(StrEnum):
    """Separate identities even when their inputs happen to be equal."""

    KEY = "etl-craft/protection-key/v1"
    VALUE = "etl-craft/protection-value/v1"
    ERASURE = "etl-craft/erasure-key/v1"
    CHECK = "etl-craft/privacy-key-check/v1"


class ErasureAction(StrEnum):
    """How subsequent writes handle a registered identifier."""

    DROP = "DROP"
    ANONYMIZE = "ANONYMIZE"
