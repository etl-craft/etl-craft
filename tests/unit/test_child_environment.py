"""Task processes receive ambient variables appropriate to their execution topology."""

import pytest

from etl_craft.execution.child_environment import child_environment

pytestmark = pytest.mark.unit


def test_agent_task_inherits_source_environment_without_reserved_variables(monkeypatch):
    monkeypatch.setenv("MONGO_PASSWORD", "source-test-value")
    monkeypatch.setenv("ETL_CRAFT_PROFILE", "prod")
    monkeypatch.setenv("ETL_CRAFT_TOKEN", "token-test-value")
    monkeypatch.setenv("ETL_CRAFT_ATTEMPT_OWNER", "owner-test-value")
    environment = child_environment()
    assert environment["MONGO_PASSWORD"] == "source-test-value"
    assert not any(name.startswith("ETL_CRAFT_") for name in environment)


def test_local_tasks_inherit_host_environment_without_supervisor_credentials(monkeypatch):
    monkeypatch.setenv("SOURCE_PASSWORD", "source-test-value")
    monkeypatch.setenv("ENGINE_PASSWORD", "engine-test-value")
    monkeypatch.setenv("PRIVACY_HMAC", "privacy-test-value")
    monkeypatch.setenv("ETL_CRAFT_TOKEN", "token-test-value")
    monkeypatch.setenv("ETL_CRAFT_ATTEMPT_OWNER", "owner-test-value")
    environment = child_environment(host=True)
    assert environment["SOURCE_PASSWORD"] == "source-test-value"
    assert environment["ENGINE_PASSWORD"] == "engine-test-value"
    assert environment["PRIVACY_HMAC"] == "privacy-test-value"
    assert "ETL_CRAFT_TOKEN" not in environment
    assert "ETL_CRAFT_ATTEMPT_OWNER" not in environment


def test_agent_can_resolve_both_profile_selectors_without_inheriting_them(tmp_path, monkeypatch):
    from etl_craft.config import parse_config
    from etl_craft.config.loader_helpers import selected_agent_profiles

    for name in ("ETL_CRAFT_AUTH", "ETL_CRAFT_WAREHOUSE_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    raw = {
        "Secrets": {"Source_type": "ENVIRONMENT", "Profile": "ETL_CRAFT_AUTH"},
        "Engine": {"dev": {"Jdbc_url": "jdbc:sqlite:engine.db"}},
        "Warehouse": {
            "Profile": "ETL_CRAFT_WAREHOUSE_PROFILE",
            "dev": {"Jdbc_url": "jdbc:duckdb:dev.duckdb", "Schema": "main"},
            "alternate": {"Jdbc_url": "jdbc:duckdb:alternate.duckdb", "Schema": "main"},
        },
    }
    with selected_agent_profiles(
        {"ETL_CRAFT_AUTH": "dev", "ETL_CRAFT_WAREHOUSE_PROFILE": "alternate"}
    ):
        config = parse_config(raw, tmp_path / "craft-connector.yml", agent=True)
    assert config.warehouse.name == "alternate"
    assert "ETL_CRAFT_AUTH" not in child_environment()
    assert "ETL_CRAFT_WAREHOUSE_PROFILE" not in child_environment()
