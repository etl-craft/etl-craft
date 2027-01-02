"""The generated reference pages list exactly what the code reads, and every name is explained."""

import csv
import re
import sqlite3
from contextlib import closing
from dataclasses import fields, is_dataclass
from io import StringIO
from typing import get_args

import pytest

from etl_craft.config.loader import settings_by_section
from fixtures.scripts import load

pytestmark = pytest.mark.unit

pages = load("reference_pages")
GUIDES = pages.REPO / "docs" / "guides"
GUIDE_FILES = {
    "Every task": "pipelines-and-tasks.md",
    "SQL": "sql-tasks.md",
    "SQL_SCRIPT": "sql-scripts.md",
    "PYTHON": "python-scripts.md",
    "FILE_VALIDATION": "stewardship.md",
    "BUSINESS_RULES": "business-rules.md",
    "ALERT": "alerts.md",
    "EVENT_WAIT": "event-waits.md",
    "RUN_PIPELINE": "pipeline-triggers.md",
}
SCHEMAS = pages.REPO / "src" / "etl_craft" / "dialects" / "engine"


def test_every_setting_is_shown_in_the_annotated_reference_or_an_example():
    unshown = [
        f"{section}.{key}"
        for section, keys in settings_by_section().items()
        for key in keys
        if not pages.setting_sources(key)
    ]
    assert unshown == []
    email = settings_by_section()["Orchestration.Email"]
    annotated = pages.ANNOTATED.read_text(encoding="utf-8")
    assert [key for key in email if not pages.written_in(key, annotated)] == []


def test_every_task_parameter_is_explained_in_its_handlers_guide():
    unexplained = []
    for handler, params in pages.handler_parameters().items():
        guide = (GUIDES / GUIDE_FILES[handler]).read_text(encoding="utf-8")
        for name, _ in params:
            named = re.search(rf"\b{name}\b", guide)
            if not named and f"`{pages.OUTCOME_PATTERNS.get(name)}`" not in guide:
                unexplained.append(f"{handler}: {name}")
    assert unexplained == []


def test_the_parameter_page_lists_what_each_handler_reads():
    page = pages.task_parameters_page()
    assert (
        "| `SCHEMA_EVOLUTION` | `bool` | `false` | `true`, `false` | "
        "`OVERWRITE_TABLE`, `SCD1_MERGE`, `SCD2_MERGE` |"
    ) in page
    assert "| `SCRIPT_FILE` | `string` |" in page
    assert "| `EMAIL_PIPELINES` | `list` |  |  | EMAIL channels |" in page
    assert (
        "| `TASK_TIMEOUT_SECONDS` | `int` | from `Orchestration.Task_timeout_seconds` | `>= 0` |"
        in page
    )
    assert "| `REQUIRE_UPLOADS` | `yes_no` | `N` | `Y`, `N` |" in page
    assert "refused by [`validate`](../guides/validating.md)" in page


def test_guide_defaults_match_the_task_parameter_registry():
    from etl_craft.core.enums import Handler

    drift = []
    for handler_key, filename in GUIDE_FILES.items():
        resolved = None if handler_key == "Every task" else Handler(handler_key)
        text = (GUIDES / filename).read_text(encoding="utf-8")
        for problem in pages.guide_drift_problems(text, resolved):
            drift.append(f"{filename}: {problem}")
    assert drift == []
    # Prove the check catches a guide that disagrees with the registry.
    bad = pages.guide_drift_problems("`ALLOW_EMPTY` defaults to `false`.", Handler.SQL)
    assert any("ALLOW_EMPTY" in problem and "true" in problem for problem in bad)


@pytest.mark.parametrize("dialect", ["postgres", "sqlite"])
def test_every_engine_db_table_is_described_and_read_whole(dialect):
    tables = pages.schema_tables(SCHEMAS / dialect / "schema.sql")
    text = (SCHEMAS / dialect / "schema.sql").read_text(encoding="utf-8")
    assert [t.name for t in tables] == re.findall(r"^CREATE TABLE (\w+)", text, re.MULTILINE)
    assert [t.name for t in tables if not t.comment] == []


def created_schema():
    """Create the SQLite schema in memory and return its connection."""
    text = (SCHEMAS / "sqlite" / "schema.sql").read_text(encoding="utf-8")
    conn = sqlite3.connect(":memory:")
    for name in set(re.findall(r"\b(etl_craft_\w+)\(", text)):
        conn.create_function(name, -1, lambda *_: "x")
    conn.executescript(text)
    return conn


@pytest.mark.parametrize("dialect", ["postgres", "sqlite"])
def test_the_schema_reference_reads_the_columns_keys_and_links_the_database_has(dialect):
    with closing(created_schema()) as conn:
        for table in pages.schema_tables(SCHEMAS / dialect / "schema.sql"):
            info = conn.execute(f"PRAGMA table_info({table.name})").fetchall()
            assert [c.name for c in table.columns] == [name for _, name, *_ in info], table.name
            assert set(table.primary) == {name for _, name, *_, key in info if key}, table.name
            links = {(c, link.parent) for link in table.links for c in link.columns}
            found = conn.execute(f"PRAGMA foreign_key_list({table.name})").fetchall()
            assert links == {(column, parent) for _, _, parent, column, *_ in found}, table.name


def test_the_schema_page_lists_and_draws_every_table_and_link():
    page = pages.schema_page()
    tables = pages.schema_tables()
    placed = [name for names in pages.SCHEMA_AREAS.values() for name in names]
    histories = [t.name for t in tables if re.fullmatch(r"AUD_CFG_\w+_HISTORY", t.name)]
    assert sorted(placed + histories) == sorted(t.name for t in tables)
    for table in tables:
        assert f"### `{table.name}`" in page
        if table.name in histories:
            continue
        assert f"| [`{table.name}`](#{table.name.lower()}) | {table.summary} |" in page
        for link in table.links:
            line = rf'{link.parent} \S+ {table.name} : "{", ".join(link.columns)}"'
            assert re.search(line, page), line


def test_the_schema_list_opens_as_one_row_per_column():
    rows = list(csv.DictReader(StringIO(pages.schema_csv())))
    tables = pages.schema_tables()
    assert [(r["TABLE_NAME"], r["COLUMN_NAME"]) for r in rows] == [
        (table.name, column.name) for table in tables for column in table.columns
    ]
    assert all(row["AREA"] and row["WHAT_IT_HOLDS"] and row["TYPE"] for row in rows)
    found = {(r["TABLE_NAME"], r["COLUMN_NAME"]): r for r in rows}
    assert found["CFG_TASKS", "PIPELINE_ID"]["REFERS_TO"] == "CFG_PIPELINES.PIPELINE_ID"
    assert found["CFG_ACCESS_GRANTS", "PROJECT_ID"]["REFERS_TO"] == (
        "CFG_PROJECTS.PROJECT_ID, CFG_PIPELINES.PROJECT_ID"
    )
    assert found["CFG_PROJECTS", "PROJECT_ID"]["PRIMARY_KEY_FLAG"] == "Y"


def test_the_schema_page_shows_types_allowed_values_and_unique_keys():
    page = pages.schema_page()
    assert "### `AUD_RUN_INTERVENTIONS`" in page
    assert "### `AUD_TASK_ATTEMPTS`" in page
    assert "### `AUD_GATE_DECISIONS`" in page
    assert "| `LEASE_OWNER_ID` | `VARCHAR` |" in page
    assert "| `CONSUME_REPAIRS_FLAG` | `VARCHAR` | no | `'Y'` | `Y`, `N` |" in page
    assert "| `REFRESH_TYPE` | `VARCHAR` | no |  | `FULL`, `INCREMENTAL` |" in page
    assert "Unique: `PROJECT_ID, PIPELINE_CODE`." in page
    assert "| `ACTIVE_FLAG` | `VARCHAR` | no | `'Y'` | `Y`, `N` |" in page


def test_the_configuration_page_has_every_section():
    page = pages.configuration_page()
    for section in settings_by_section():
        assert f"## `{section}`" in page
    assert "| `Dependency_gates` | [`craft-connector.example.yml`]" in page


def test_bundle_ownership_and_approval_columns_include_their_final_constraints():
    tables = {table.name: table for table in pages.schema_tables()}
    columns = {column.name: column for column in tables["AUD_PROJECT_BUNDLES"].columns}
    assert not columns["PROJECT_ID"].nullable
    assert columns["PROJECT_ID"].default == "1"
    assert not columns["CONNECTIONS_SHA256"].nullable
    assert columns["CONNECTIONS_APPROVED_FLAG"].allowed == ["Y", "N"]


def test_every_versioned_json_identifier_has_a_reference_section():
    pattern = r"etl-craft/[a-z0-9_-]+/[0-9]+\b"
    literals = {
        identifier
        for path in (pages.REPO / "src").rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
        for identifier in re.findall(pattern, path.read_text(encoding="utf-8", errors="ignore"))
    }
    page = pages.json_documents_page()
    rendered = set(re.findall(rf"^`({pattern})`$", page, re.MULTILINE))
    assert literals - rendered == pages.NON_DOCUMENT_IDENTIFIERS
    assert rendered <= literals
    assert "| `mapped` | tuple[" in page
    assert "Managed columns whose values come from the SELECT." in page
    nested_anchors = re.findall(r"\n### .* \{ #(fields-[^ ]+) \}", page)
    assert nested_anchors
    assert len(nested_anchors) == len(set(nested_anchors))
    assert set(re.findall(r"\]\(#(fields-[^)]+)\)", page)) == set(nested_anchors)


def test_every_action_documents_its_request_and_response():
    actions = pages.actions_page()
    documents = pages.json_documents_page()
    for name, action in pages.ACTIONS.items():
        start = f"### `{name}` {{ #{pages.action_anchor(name)} }}"
        assert start in actions, name
        section = actions.split(start, 1)[1].split("\n### ", 1)[0]
        if action.request is pages.NoInput:
            assert "**Request:** none" in section, name
        for item in fields(action.request):
            if item.init:
                assert f"| `{item.name}` |" in section, name
        if action.streams:
            assert "**Response:** a byte stream" in section, name
        elif action.method is not None and action.result is None:
            assert "**Response:** no content (204)" in section, name
        elif action.method is not None:
            for cls in get_args(action.result) or (action.result,):
                assert isinstance(cls, type) and is_dataclass(cls), name
                schema = getattr(cls, "SCHEMA", None)
                assert isinstance(schema, str) and f"\n`{schema}`\n" in documents, name
                assert (
                    f"[`{schema}`](json-documents.md#{pages.document_anchor(schema)})" in section
                ), name
    setup = actions.split("### `setup` ", 1)[1].split("\n### ", 1)[0]
    assert "[`etl-craft/setup/1`](json-documents.md#setup-1)" in setup
    init = actions.split("### `init-db` ", 1)[1].split("\n### ", 1)[0]
    assert "**Response:** No JSON document (host-only)" in init
    for name, cls in pages.HOST_JSON.items():
        assert is_dataclass(cls) and isinstance(cls.SCHEMA, str), name
        assert f"\n`{cls.SCHEMA}`\n" in documents, name
        assert f"JSON output of `etl-craft {name} --json`" in actions, name


def test_the_guide_mirrors_only_tables_that_have_a_primary_key():
    """Snowflake blocks updates on a mirrored table without one, which stops etl-craft."""
    schema = (SCHEMAS / "postgres" / "schema.sql").read_text(encoding="utf-8")
    tables = dict(re.findall(r"^CREATE TABLE (\w+) \((.*?)^\)", schema, re.MULTILINE | re.DOTALL))
    without_key = {name for name, body in tables.items() if "PRIMARY KEY" not in body}
    guide = (pages.REPO / "docs/deploying/cloning.md").read_text(encoding="utf-8")
    mirrored = {name.upper() for name in re.findall(r"'etl_craft\.(aud_\w+)'", guide)}
    assert not without_key, "give each one a primary key; change-data-capture tools need it"
    assert mirrored and mirrored <= tables.keys()
