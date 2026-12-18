"""Hash-only protection boundaries shared by local and remote callers."""

import pytest

from etl_craft.core.enums_protection import ProtectionKind, ProtectionStatus
from etl_craft.core.errors import UsageError
from etl_craft.core.protection import (
    MAX_PROTECTION_COLUMNS,
    MAX_PROTECTION_EVENTS,
    ProtectionEvent,
    ProtectionPage,
    ProtectionReport,
    validate_cursor,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("value", ["private-value", "a" * 31, "A" * 32])
def test_non_hash_business_text_is_refused_without_echoing_it(value):
    with pytest.raises(UsageError) as error:
        ProtectionEvent(ProtectionKind.WRITE, value, ("name",), ("b" * 32,))
    assert value not in str(error.value)
    assert "32 hex digits" in str(error.value)


@pytest.mark.parametrize("case", ["empty", "oversized", "duplicate", "length", "row_scope", "hash"])
def test_event_column_and_hash_lists_are_bounded_and_unambiguous(case):
    columns, hashes = ("name",), ("b" * 32,)
    if case == "empty":
        columns, hashes = (), ()
    elif case == "oversized":
        columns = tuple(f"c_{i}" for i in range(MAX_PROTECTION_COLUMNS + 1))
        hashes = ("b" * 32,) * len(columns)
    elif case == "duplicate":
        columns, hashes = ("name", "name"), ("b" * 32, "b" * 32)
    elif case == "length":
        hashes = ()
    elif case == "row_scope":
        columns = ("*",)
    else:
        hashes = ("private-value",)
    with pytest.raises(UsageError):
        ProtectionEvent(ProtectionKind.WRITE, "a" * 32, columns, hashes)


def test_report_and_page_refuse_exceeding_the_shared_limit():
    event = ProtectionEvent(ProtectionKind.WRITE, "a" * 32, ("name",), ("b" * 32,))
    with pytest.raises(UsageError, match=str(MAX_PROTECTION_EVENTS)):
        ProtectionReport(ProtectionStatus.PENDING, (event,) * (MAX_PROTECTION_EVENTS + 1))
    with pytest.raises(UsageError, match="nonempty"):
        ProtectionReport(ProtectionStatus.PENDING)
    with pytest.raises(UsageError, match="existing request"):
        ProtectionReport(ProtectionStatus.COMMITTED)
    assert ProtectionPage((), None).records == ()


@pytest.mark.parametrize("cursor", [-1, 2**63])
def test_cursor_must_fit_an_engine_db_identity(cursor):
    with pytest.raises(UsageError, match="restart the read"):
        validate_cursor(cursor)


def test_uppercase_warehouse_labels_match_canonical_cell_names():
    from etl_craft.dialects.warehouse.protection import ProtectionSql

    sql = ProtectionSql("people", "locks", "t.ID", {}, "fingerprint")
    stage = sql.protect_stage("incoming", ("ID", "NAME"), delete=False)
    prevented = sql.prevented("incoming", ("ID", "NAME"), delete=False)
    assert "p.column_name = 'name'" in stage
    assert "THEN t.NAME" in stage
    assert "p.column_name IN ('*', 'name')" in prevented
    assert "p.column_name = 'NAME'" not in stage


@pytest.mark.parametrize(
    "kind",
    [
        "INTEGER[]",
        "VARCHAR(20)[]",
        "TIMESTAMP[]",
        "INTEGER ARRAY",
        "ARRAY(INTEGER)",
        "STRUCT(name VARCHAR)",
        "DOUBLE",
    ],
)
def test_protection_type_check_names_every_unsupported_business_column(kind):
    from etl_craft.dialects.warehouse.duckdb import DuckDBWarehouse
    from etl_craft.handlers.sql.protection_columns import type_problems

    problems = type_problems(DuckDBWarehouse(), "main.people", {"id": "BIGINT", "details": kind})
    assert len(problems) == 1
    for part in (
        "main.people",
        "details",
        kind,
        "canonical scalar hash",
        "cast it to a scalar type in the SELECT",
    ):
        assert part in problems[0]


@pytest.mark.parametrize("upload_id", [0, -1, True, 2**63, "raw-value"])
def test_upload_event_identity_must_be_a_positive_bounded_integer(upload_id):
    event = ProtectionEvent(ProtectionKind.UNLOCK, "a" * 32, ("name",), ("b" * 32,))
    with pytest.raises(UsageError, match="accepted upload identity"):
        ProtectionReport(ProtectionStatus.PENDING, (event,), upload_id=upload_id)


@pytest.mark.parametrize(
    "kind", [ProtectionKind.REHASH, ProtectionKind.HARD_DELETE, ProtectionKind.ERASURE]
)
def test_engine_mutation_cannot_claim_upload_provenance(kind):
    event = ProtectionEvent(kind, "a" * 32, ("name",), ("b" * 32,))
    with pytest.raises(UsageError, match="non-upload event kind"):
        ProtectionReport(ProtectionStatus.PENDING, (event,), upload_id=42)


def test_a_fingerprint_cannot_be_echoed_as_a_noncanonical_request_identity():
    value = "a" * 32
    with pytest.raises(UsageError, match="canonical server-issued UUID") as refused:
        ProtectionReport(ProtectionStatus.COMMITTED, request_id=value)
    assert value not in str(refused.value)


def test_deletion_candidates_require_canonical_request_identities():
    from etl_craft.core.protection import ProtectionCandidates

    value = "a" * 32
    with pytest.raises(UsageError, match="canonical server-issued UUID") as refused:
        ProtectionCandidates(value, ("id",))
    assert value not in str(refused.value)


@pytest.mark.parametrize("kind", ["edit", "unlock", "provenance"])
def test_protection_requests_omit_private_input_from_refusal_audits(kind):
    import json

    from etl_craft.services.operations.requests import arguments
    from etl_craft.services.operations.values import ValueEdit, ValueKey, ValueUnlock

    value = "private-person-identifier"
    common = {"pipeline_code": "P", "task_code": "load", "key": {"id": value}}
    if kind == "edit":
        request = ValueEdit(**common, values={"name": value}, reason="correct " + value)
    elif kind == "unlock":
        request = ValueUnlock(**common, reason="release " + value)
    else:
        request = ValueKey(**common)
    assert value not in json.dumps(arguments(request))
    assert value not in repr(request)
    assert arguments(request)["pipeline_code"] == "P"


def test_lock_reads_rank_only_the_keys_being_changed():
    """The latest-version window reads the staged keys, not the whole target."""
    from etl_craft.dialects.warehouse.protection import ProtectionSql

    sql = ProtectionSql("people", "locks", "t.ID", {}, "fingerprint")
    statements = (
        sql.protect_stage("incoming", ("ID", "NAME"), delete=False),
        sql.prevented("incoming", ("ID", "NAME"), delete=False),
    )
    for statement in statements:
        window = statement.split("ROW_NUMBER() OVER", 1)[1].split(") v WHERE etl_rank = 1", 1)[0]
        assert "FROM people t WHERE t.ID IN (SELECT s.ID FROM incoming s)" in window
