"""S7.BW: Show_code, Show_ddl, bundled host docs_site inheritance, and SQL_SCRIPT unmasking."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from etl_craft.config import load_config
from etl_craft.config.model import DocsSiteConfig
from etl_craft.config.project import pinned_config
from etl_craft.core.errors import ConfigurationError
from etl_craft.core.redaction import registering
from etl_craft.handlers.sql_script import statement_text
from etl_craft.services.catalog.collect import Catalog, TableAsset
from etl_craft.services.catalog.live import code_problem, read_definition

pytestmark = pytest.mark.unit


def _write_connector(path: Path, docs_site: dict[str, object] | None = None) -> Path:
    raw: dict[str, object] = {
        "Secrets": {"Source_type": "ENVIRONMENT"},
        "Orchestration": {"Project": "demo"},
        "Engine": {
            "dev": {
                "Jdbc_url": f"jdbc:sqlite:///{path.parent / 'engine.db'}",
                "Schema": "main",
                "Auth_mode": "NONE",
            }
        },
        "Warehouse": {
            "Name": "DuckDB",
            "Table_format": "NATIVE",
            "dev": {
                "Jdbc_url": f"jdbc:duckdb:{path.parent / 'wh.duckdb'}",
                "Schema": "main",
                "Auth_mode": "NONE",
            },
        },
    }
    if docs_site is not None:
        raw["Docs_site"] = docs_site
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path


def test_pinned_config_inherits_host_docs_site_settings(tmp_path: Path):
    host_path = _write_connector(
        tmp_path / "host.yml",
        docs_site={"dev": {"Show_code": True, "Show_ddl": False}},
    )
    bundle_path = _write_connector(tmp_path / "bundle.yml")
    host = load_config(host_path)
    assert host.docs_site.show_code is True
    assert host.docs_site.show_ddl is False

    pinned = pinned_config(host, bundle_path, "demo")
    assert pinned.docs_site == host.docs_site
    assert pinned.docs_site.show_code is True
    assert pinned.docs_site.show_ddl is False


def test_show_definition_is_refused_naming_show_code_and_show_ddl(tmp_path: Path):
    path = _write_connector(
        tmp_path / "bad.yml",
        docs_site={"dev": {"Show_definition": True}},
    )
    with pytest.raises(ConfigurationError) as raised:
        load_config(path)
    msg = str(raised.value)
    assert "Show_definition" in msg
    assert "Show_code" in msg
    assert "Show_ddl" in msg


def test_show_ddl_and_show_code_act_independently():
    calls: list[str] = []

    class _FakeDialect:
        def live_definition(self, conn, target, kind):
            calls.append("live_definition")
            return "CREATE TABLE t (id INT)"

        def live_grants(self, conn, target):
            calls.append("live_grants")
            return ()

        def table_comment(self, conn, target):
            return None

        def column_comments(self, conn, target):
            return {}

    from datetime import UTC, datetime

    catalog = Catalog(
        generated_at=datetime.now(UTC),
        pipelines={},
        tasks={},
        tables={},
        rules={},
        scripts={},
        column_edges=[],
        table_edges=[],
        show_code=True,
        show_ddl=False,
    )
    assert code_problem(catalog, "P.load") is None
    table = TableAsset(name="main.t")
    read_definition(_FakeDialect(), None, table, "main.t", ddl=catalog.show_ddl)  # type: ignore[arg-type]
    assert calls == []
    assert table.ddl is None
    assert table.ddl_problem is not None and "Show_ddl: true" in table.ddl_problem

    hidden_code = replace(catalog, show_code=False, show_ddl=True)
    msg = code_problem(hidden_code, "P.load")
    assert msg is not None and "Show_code: true" in msg
    table2 = TableAsset(name="main.t")
    read_definition(_FakeDialect(), None, table2, "main.t", ddl=hidden_code.show_ddl)  # type: ignore[arg-type]
    assert calls == ["live_grants", "live_definition"]
    assert table2.ddl == "CREATE TABLE t (id INT)"


def test_sql_script_keeps_literals_and_masks_connector_secrets():
    with registering("secret-db-password-999"):
        rendered = statement_text(
            "INSERT INTO raw.events VALUES ('normal-literal', 'secret-db-password-999')"
        )
    assert "normal-literal" in rendered
    assert "secret-db-password-999" not in rendered
    assert isinstance(DocsSiteConfig(), DocsSiteConfig)
