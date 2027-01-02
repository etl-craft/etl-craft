"""Warehouse dialects and connections without a warehouse: registry, SQL fragments, auth."""

import re
import warnings
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy.engine import URL

from etl_craft.config import (
    CloningConfig,
    ConnectionProfile,
    parse_config,
)
from etl_craft.config.targets import parse_warehouse_url
from etl_craft.core.enums import TableFormat
from etl_craft.core.errors import ConfigurationError, HandlerError
from etl_craft.dialects import credentials
from etl_craft.dialects.engine.postgres import KEEPALIVES
from etl_craft.dialects.warehouse import all_dialects, for_key, resolve
from etl_craft.warehouse import connection

pytestmark = pytest.mark.unit

POSTGRES = "jdbc:postgresql://wh:5432/analytics?sslmode=require"
TRINO = "jdbc:trino://trino.internal:8443/iceberg/analytics"
DATABRICKS = "jdbc:databricks://adb-1.azuredatabricks.net:443/default;httpPath=/sql/1.0/w/1"
SNOWFLAKE = "jdbc:snowflake://org-acct.snowflakecomputing.com/?db=ANALYTICS&schema=PUBLIC"


def profile(auth_mode, jdbc_url, user="etl", **extra):
    return ConnectionProfile("WAREHOUSE", "dev", jdbc_url, user, auth_mode, extra)


def config_for(
    warehouse_profile, table_format=TableFormat.NATIVE, *, path=Path("/tmp/craft-connector.yml")
):
    return parse_config(
        {
            "Secrets": {"Source_type": "ENVIRONMENT"},
            "Orchestration": {},
            "Engine": {"dev": {"Jdbc_url": "jdbc:sqlite:e.db", "Schema": "main"}},
            "Warehouse": {
                **(
                    {"Name": "DuckDB"}
                    if warehouse_profile.jdbc_url.startswith("jdbc:duckdb:")
                    else {}
                ),
                "Table_format": table_format,
                "dev": {
                    "Jdbc_url": warehouse_profile.jdbc_url,
                    "User": warehouse_profile.user,
                    "Auth_mode": warehouse_profile.auth_mode,
                    "Secret": warehouse_profile.extra.get(
                        "secret_var", "ETL_CRAFT_DIALECT_TEST_SECRET"
                    ),
                    **(
                        {"Catalog": "iceberg"}
                        if table_format == TableFormat.ICEBERG
                        and warehouse_profile.jdbc_url.startswith("jdbc:duckdb:")
                        else {}
                    ),
                    "Schema": "analytics" if warehouse_profile.jdbc_url == TRINO else "main",
                    **{
                        key[:1].upper() + key[1:]: value
                        for key, value in warehouse_profile.extra.items()
                        if key != "secret_var"
                    },
                },
            },
        },
        path,
    )


@pytest.fixture(autouse=True)
def configured_secret(monkeypatch):
    monkeypatch.setenv("ETL_CRAFT_DIALECT_TEST_SECRET", "test-secret")


@pytest.fixture
def captured(monkeypatch):
    """Record what each connection hands the driver, instead of connecting."""
    seen = {}

    def fake_connect(url, extra=None):
        seen["url"] = url
        seen["args"] = extra or {}
        return object()

    monkeypatch.setattr(connection, "dbapi_connect", fake_connect)
    return seen


@pytest.fixture
def minted(monkeypatch):
    """Replace the OAuth exchange with a recorder returning numbered tokens."""
    calls = []

    def fake_token(token_url, client_id, client_secret, scope=None):
        calls.append((token_url, client_id, client_secret, scope))
        return f"access-token-{len(calls)}"

    monkeypatch.setattr(credentials, "client_credentials_token", fake_token)
    return calls


def connect(auth_mode, jdbc_url, secret="", table_format=TableFormat.NATIVE, **kwargs):
    warehouse = profile(auth_mode, jdbc_url, **kwargs)
    url = parse_warehouse_url(jdbc_url)
    dialect = resolve(url.dialect, table_format)
    return connection.warehouse_creator(dialect, warehouse, secret, url)()


# The registry


@pytest.mark.parametrize(
    ("name", "table_format", "key"),
    [
        ("postgresql+psycopg", "NATIVE", "postgres"),
        ("duckdb", "NATIVE", "duckdb"),
        ("duckdb", "ICEBERG", "duckdb_iceberg"),
        ("trino", "NATIVE", "trino_iceberg"),
        ("databricks", "NATIVE", "databricks"),
        ("databricks", "ICEBERG", "databricks_iceberg"),
        ("snowflake", "NATIVE", "snowflake"),
        ("snowflake", "ICEBERG", "snowflake_iceberg"),
    ],
)
def test_resolve(name, table_format, key):
    assert resolve(name, table_format).spec.key == key


def test_a_database_without_a_dialect_is_refused_naming_the_supported_ones():
    with pytest.raises(
        ConfigurationError, match=r"'oracle' is not a supported warehouse; .*DuckDB"
    ):
        resolve("oracle", "NATIVE")


def test_postgres_has_no_iceberg_dialect():
    with pytest.raises(ConfigurationError, match="always native"):
        resolve("postgresql", "ICEBERG")


def test_every_dialect_is_registered_once_with_its_spec():
    keys = [dialect.spec.key for dialect in all_dialects()]
    assert len(keys) == len(set(keys)) == 9
    for dialect in all_dialects():
        assert for_key(dialect.spec.key) is dialect
    with pytest.raises(LookupError):
        for_key("oracle")


@pytest.mark.parametrize(
    ("key", "single_writer", "primary_keys", "temporary"),
    [
        ("postgres", False, True, True),
        ("duckdb", True, True, True),
        ("duckdb_iceberg", False, False, True),
        ("trino_iceberg", False, False, False),
        ("databricks", False, False, False),
        ("databricks_iceberg", False, False, False),
        ("snowflake", False, False, True),
        ("snowflake_iceberg", False, False, True),
    ],
)
def test_what_each_warehouse_supports(key, single_writer, primary_keys, temporary):
    dialect = for_key(key)
    assert dialect.single_writer is single_writer
    assert dialect.enforces_primary_keys is primary_keys
    assert dialect.temporary_tables is temporary
    assert dialect.scratch_table_keyword() == ("TEMPORARY TABLE" if temporary else "TABLE")


# SQL fragments


def test_hash_expressions():
    encoded = (
        "CASE WHEN a IS NULL THEN 'N' ELSE 'V' || "
        "CAST(LENGTH(CAST(a AS VARCHAR)) AS VARCHAR) || ':' || CAST(a AS VARCHAR) END"
    )
    assert for_key("postgres").hash_expression(["a"]) == f"MD5({encoded})"
    assert (
        for_key("databricks").hash_expression(["a"])
        == f"MD5({encoded.replace('VARCHAR', 'STRING')})"
    )
    assert (
        for_key("trino_iceberg").hash_expression(["a"]) == f"lower(to_hex(md5(to_utf8({encoded}))))"
    )


@pytest.mark.parametrize("key", ["postgres", "duckdb", "snowflake", "databricks", "trino_iceberg"])
def test_connections_pin_utc_and_close_the_setup_cursor(key):
    from unittest.mock import Mock

    conn = Mock()
    dialect = for_key(key)
    dialect.on_connect(conn, None, "")
    if dialect.session_connect_args:
        conn.cursor.assert_not_called()
        assert "UTC" in str(dialect.session_connect_args)
        return
    assert "UTC" in conn.cursor.return_value.execute.call_args.args[0]
    conn.cursor.return_value.close.assert_called_once()
    if key == "postgres":
        conn.commit.assert_called_once()


@pytest.mark.parametrize("key", ["postgres", "duckdb", "snowflake", "databricks", "trino_iceberg"])
@pytest.mark.parametrize("kind", ["DOUBLE", "REAL", "FLOAT", "ARRAY", "NUMERIC"])
def test_unsafe_hash_types_are_refused(key, kind):
    from etl_craft.core.errors import HandlerError

    with pytest.raises(HandlerError, match=r"cast to|without a declared scale") as failure:
        for_key(key).hash_expression(["amount"], [kind])
    assert not failure.value.retryable


def test_audit_column_types():
    assert for_key("postgres").audit_column_type("EC_CREATED_AT") == "TIMESTAMP WITH TIME ZONE"
    assert for_key("databricks").audit_column_type("EC_UPDATED_AT") == "TIMESTAMP"
    assert for_key("snowflake_iceberg").audit_column_type("EC_CREATED_AT") == "TIMESTAMP_NTZ(6)"
    assert for_key("snowflake_iceberg").audit_column_type("EC_ROW_HASH") == "VARCHAR(32)"


@pytest.mark.parametrize(
    ("key", "declared", "stored"),
    [
        ("duckdb", "TIMESTAMP(6) WITH TIME ZONE", "TIMESTAMP WITH TIME ZONE"),
        ("duckdb_iceberg", "timestamp(6) with time zone", "TIMESTAMP WITH TIME ZONE"),
        ("duckdb", "timestamp(6) without time zone", "TIMESTAMP"),
        ("duckdb", "TIMESTAMP(3)", "TIMESTAMP_MS"),
        # DuckDB refuses this one, rather than etl-craft storing a precision nobody declared.
        ("duckdb", "TIMESTAMP(3) WITH TIME ZONE", "TIMESTAMP(3) WITH TIME ZONE"),
        ("databricks", "VARCHAR", "STRING"),
        ("databricks", "VARCHAR(20)", "VARCHAR(20)"),
        ("databricks_iceberg", "TIMESTAMP(6) WITH TIME ZONE", "TIMESTAMP"),
        ("databricks", "TIMESTAMP(3) WITH TIME ZONE", "TIMESTAMP(3) WITH TIME ZONE"),
        ("postgres", "TIMESTAMP(6) WITH TIME ZONE", "TIMESTAMP(6) WITH TIME ZONE"),
        ("snowflake", "TIMESTAMP(6) WITH TIME ZONE", "TIMESTAMP_TZ(6)"),
        ("snowflake_iceberg", "TIMESTAMP(6) WITH TIME ZONE", "TIMESTAMP_LTZ(6)"),
        ("snowflake_iceberg", "VARCHAR(20)", "VARCHAR"),
        ("trino_iceberg", "VARCHAR(20)", "VARCHAR"),
    ],
)
def test_a_declared_type_becomes_the_one_its_warehouse_stores(key, declared, stored):
    assert for_key(key).evolution_column_type(declared) == stored


def test_alter_keywords():
    assert for_key("snowflake_iceberg").alter_table_keyword() == "ALTER ICEBERG TABLE"
    assert for_key("snowflake").alter_table_keyword() == "ALTER TABLE"


class RecordingConnection:
    def __init__(self):
        self.statements = []

    def execute(self, statement, *args):
        self.statements.append(str(statement))


def created(key, params=None):
    conn = RecordingConnection()
    for_key(key).create_table_as(conn, "cat.s.t", "SELECT 1 AS id", params or {})
    return conn.statements[0]


def test_create_table_as_in_each_format():
    assert created("postgres") == "CREATE TABLE cat.s.t AS SELECT 1 AS id"
    assert created("databricks") == "CREATE TABLE cat.s.t USING DELTA AS SELECT 1 AS id"
    assert created("databricks_iceberg") == (
        "CREATE TABLE cat.s.t USING DELTA TBLPROPERTIES ('delta.enableIcebergCompatV2' = "
        "'true', 'delta.universalFormat.enabledFormats' = 'iceberg') AS SELECT 1 AS id"
    )
    assert created("snowflake_iceberg") == (
        "CREATE ICEBERG TABLE cat.s.t EXTERNAL_VOLUME = 'SNOWFLAKE_MANAGED' ICEBERG_VERSION = 2 "
        "CATALOG = 'SNOWFLAKE' AS SELECT 1 AS id"
    )


def test_databricks_external_location():
    params = {"EXTERNAL_LOCATION": "abfss://lake@acct.dfs.core.windows.net/sales/t"}
    assert created("databricks", params) == (
        "CREATE TABLE cat.s.t USING DELTA LOCATION "
        "'abfss://lake@acct.dfs.core.windows.net/sales/t' AS SELECT 1 AS id"
    )
    # LOCATION comes before the UniForm properties.
    assert created("databricks_iceberg", {"EXTERNAL_LOCATION": "s3://lake/t"}).startswith(
        "CREATE TABLE cat.s.t USING DELTA LOCATION 's3://lake/t' TBLPROPERTIES ("
    )
    with pytest.raises(HandlerError, match="EXTERNAL_LOCATION must not contain a quote"):
        created("databricks", {"EXTERNAL_LOCATION": "s3://it's"})


def test_databricks_mirrors_are_external_under_the_cloning_base_location():
    dialect = for_key("databricks_iceberg")
    ddl = dialect.mirror_table_ddl("m", "id INT", CloningConfig(base_location="s3://lake/clones/"))
    assert ddl.startswith("CREATE TABLE m (id INT) USING DELTA LOCATION 's3://lake/clones/m'")
    assert for_key("databricks").mirror_table_ddl("m", "id INT", CloningConfig()) == (
        "CREATE TABLE m (id INT) USING DELTA"
    )
    with pytest.raises(ConfigurationError, match="must not contain a quote"):
        dialect.mirror_table_ddl("m", "id INT", CloningConfig(base_location="s3://'"))
    assert for_key("postgres").mirror_table_ddl("m", "id INT", CloningConfig()) is None


def test_snowflake_iceberg_on_a_customer_volume_and_an_external_catalog():
    volume = {"EXTERNAL_VOLUME": "LAKE_VOL", "BASE_LOCATION": "sales/t"}
    assert created("snowflake_iceberg", volume) == (
        "CREATE ICEBERG TABLE cat.s.t EXTERNAL_VOLUME = 'LAKE_VOL' ICEBERG_VERSION = 2 "
        "CATALOG = 'SNOWFLAKE' BASE_LOCATION = 'sales/t' AS SELECT 1 AS id"
    )
    external = {**volume, "CATALOG": "GLUE_CATALOG"}
    assert "CATALOG = 'GLUE_CATALOG'" in created("snowflake_iceberg", external)


@pytest.mark.parametrize(
    ("params", "problem"),
    [
        ({"EXTERNAL_VOLUME": "LAKE_VOL"}, "needs BASE_LOCATION"),
        ({"CATALOG": "GLUE_CATALOG"}, "needs an EXTERNAL_VOLUME"),
        ({"CATALOG": "glue-catalog", "EXTERNAL_VOLUME": "V", "BASE_LOCATION": "p"}, "identifier"),
        ({"EXTERNAL_VOLUME": "V'", "BASE_LOCATION": "p"}, "must not contain a quote"),
    ],
)
def test_snowflake_iceberg_storage_problems(params, problem):
    with pytest.raises(HandlerError, match=problem):
        created("snowflake_iceberg", params)


def test_task_storage_problem_reports_without_raising():
    dialect = for_key("snowflake_iceberg")
    assert dialect.task_storage_problem({}) is None
    assert "BASE_LOCATION" in dialect.task_storage_problem({"EXTERNAL_VOLUME": "V"})
    assert for_key("postgres").task_storage_problem({"EXTERNAL_VOLUME": "V"}) is None


def test_trino_mirrors_delete_old_metadata_files():
    assert for_key("trino_iceberg").mirror_table_ddl("m", "id INT", CloningConfig()) == (
        "CREATE TABLE m (id INT) "
        "WITH (delete_after_commit_enabled = true, max_previous_versions = 10)"
    )


@pytest.mark.parametrize(
    "cloning,storage",
    [
        (CloningConfig(), "'SNOWFLAKE_MANAGED' ICEBERG_VERSION = 2 CATALOG = 'SNOWFLAKE'"),
        (
            CloningConfig(external_volume="VOL", base_location="clones"),
            "'VOL' ICEBERG_VERSION = 2 CATALOG = 'SNOWFLAKE' BASE_LOCATION = 'clones/m'",
        ),
    ],
)
def test_snowflake_iceberg_mirrors_use_managed_storage_or_a_named_volume(cloning, storage):
    assert for_key("snowflake_iceberg").mirror_table_ddl("m", "id INT", cloning) == (
        f"CREATE ICEBERG TABLE m (id INT) EXTERNAL_VOLUME = {storage}"
    )


@pytest.mark.parametrize(
    "cloning,problem",
    [
        (CloningConfig(external_volume="VOL"), "Base_location='': expected both"),
        (CloningConfig(base_location="clones"), "External_volume='' and Base_location='clones'"),
        (
            CloningConfig(external_volume="SNOWFLAKE_MANAGED", base_location="clones"),
            "or neither, for Snowflake-managed storage",
        ),
        (CloningConfig(external_volume="VOL", base_location="c'"), "must not contain a quote"),
    ],
)
def test_snowflake_iceberg_mirrors_refuse_half_a_volume(cloning, problem):
    dialect = for_key("snowflake_iceberg")
    assert problem in dialect.cloning_storage_problem(cloning)
    with pytest.raises(ConfigurationError, match=re.escape(problem)):
        dialect.mirror_table_ddl("m", "id INT", cloning)


# Profile validation belongs to configuration parsing.


@pytest.mark.parametrize(
    ("warehouse", "error"),
    [
        (profile("KEY_FILE", "jdbc:duckdb:w.duckdb", key_file="k"), "DuckDB warehouse takes"),
        (profile("KEY_FILE", SNOWFLAKE), "needs Key_file"),
        (profile("STS", POSTGRES), "needs Region"),
        (profile("TOKEN", POSTGRES, user=""), "needs User"),
    ],
)
def test_config_refuses_modes_and_missing_auth_fields(tmp_path, warehouse, error):
    with pytest.raises(ConfigurationError, match=error):
        config_for(warehouse, path=tmp_path / "craft-connector.yml")


def test_an_unsupported_mode_is_refused_when_presenting():
    duckdb = "jdbc:duckdb:w.duckdb"
    with pytest.raises(ConfigurationError, match="not available for a DuckDB warehouse"):
        resolve("duckdb", "NATIVE").present(profile("SSO", duckdb), "", parse_warehouse_url(duckdb))
    with pytest.raises(ConfigurationError, match="needs a `user`"):
        resolve("postgresql", "NATIVE").present_bearer("t", None)


# What each connection hands the driver


def test_a_databricks_token_is_sent_as_the_literal_user_token(captured):
    connect("TOKEN", DATABRICKS + ";ConnCatalog=main", "dapi-secret", user="")
    url = captured["url"]
    assert (url.drivername, url.username, url.password) == ("databricks", "token", "dapi-secret")
    assert url.query["http_path"] == "/sql/1.0/w/1"


def test_the_databricks_driver_sends_no_usage_reports(captured):
    connect("TOKEN", DATABRICKS, "dapi-secret", user="")
    assert captured["args"]["enable_telemetry"] is False


def test_the_postgres_warehouse_authenticates_like_the_engine_db(captured, minted):
    connect("OAUTH", POSTGRES, "csecret", client_id="cid", token_url="https://idp/token")
    assert captured["args"] == {**KEEPALIVES, "password": "access-token-1"}
    assert captured["url"].password is None
    connect("KEY_FILE", POSTGRES, "pp", key_file="/k.pem", cert_file="/c.pem")
    key = {"sslkey": "/k.pem", "sslpassword": "pp", "sslcert": "/c.pem"}
    assert captured["args"] == {**KEEPALIVES, **key}
    # sslmode is in the URL's query, so an sts token's default does not override it.
    connect("PASSWORD", POSTGRES, "pw")
    assert captured["args"] == {**KEEPALIVES, "password": "pw"}
    connect("PASSWORD", f"{POSTGRES}&keepalives_idle=60", "pw")
    assert "keepalives_idle" not in captured["args"]
    assert captured["url"].query["keepalives_idle"] == "60"


def trino_auth(url: URL):
    from trino.sqlalchemy.dialect import TrinoDialect

    _, kwargs = TrinoDialect().create_connect_args(url)
    return kwargs.get("auth")


def test_trino_token_and_oauth_are_jwts_without_a_user(captured, minted):
    from trino.auth import JWTAuthentication

    connect("TOKEN", TRINO, "jwt", user="")
    assert isinstance(trino_auth(captured["url"]), JWTAuthentication)
    connect("OAUTH", TRINO, "cs", user="", client_id="cid", token_url="https://idp/token")
    assert isinstance(trino_auth(captured["url"]), JWTAuthentication)
    assert captured["url"].query["access_token"] == "access-token-1"


def test_trino_sso_and_key_file_select_the_clients_own_classes(captured):
    from trino.auth import CertificateAuthentication, OAuth2Authentication

    connect("SSO", TRINO)
    assert isinstance(trino_auth(captured["url"]), OAuth2Authentication)
    connect("KEY_FILE", TRINO, key_file="/k.pem", cert_file="/c.pem")
    assert isinstance(trino_auth(captured["url"]), CertificateAuthentication)


def test_databricks_oauth_uses_the_workspace_token_endpoint_by_default(captured, minted):
    from databricks.sqlalchemy import DatabricksDialect

    connect("OAUTH", DATABRICKS, "s", user="", client_id="sp")
    assert minted == [("https://adb-1.azuredatabricks.net/oidc/v1/token", "sp", "s", "all-apis")]
    _, kwargs = DatabricksDialect().create_connect_args(captured["url"])
    assert kwargs["access_token"] == "access-token-1"


def test_databricks_sso_asks_the_connector_for_its_browser_login(captured):
    connect("SSO", DATABRICKS, user="", client_id="app")
    assert captured["args"] == {
        "auth_type": "databricks-oauth",
        "oauth_client_id": "app",
        **for_key("databricks").session_connect_args,
    }
    assert captured["url"].password is None


def test_snowflake_oauth_is_the_connectors_own_flow(captured, minted):
    connect(
        "OAUTH", SNOWFLAKE, "csecret", client_id="cid", token_url="https://idp/token", scope="r"
    )
    assert captured["args"] == {
        "authenticator": "OAUTH_CLIENT_CREDENTIALS",
        "oauth_client_id": "cid",
        "oauth_client_secret": "csecret",
        "oauth_token_request_url": "https://idp/token",
        "oauth_scope": "r",
        **for_key("snowflake").session_connect_args,
    }
    assert minted == []


def test_snowflake_sso_sts_and_key_pair(captured):
    connect("SSO", SNOWFLAKE)
    assert captured["args"] == {
        "authenticator": "externalbrowser",
        **for_key("snowflake").session_connect_args,
    }
    connect("STS", SNOWFLAKE)
    assert captured["args"] == {
        "authenticator": "WORKLOAD_IDENTITY",
        "workload_identity_provider": "AWS",
        **for_key("snowflake").session_connect_args,
    }
    connect("KEY_FILE", SNOWFLAKE, "passphrase", key_file="/keys/rsa_key.p8")
    assert captured["args"] == {
        "private_key_file": "/keys/rsa_key.p8",
        "private_key_file_pwd": "passphrase",
        **for_key("snowflake").session_connect_args,
    }
    assert captured["url"].password is None
    connect("KEY_FILE", SNOWFLAKE, key_file="/keys/rsa_key.p8")
    assert captured["args"] == {
        "private_key_file": "/keys/rsa_key.p8",
        **for_key("snowflake").session_connect_args,
    }


def test_the_snowflake_connector_accepts_every_argument_the_dialect_sends():
    from dataclasses import fields

    from snowflake.connector.connection_config import ConnectionConfig

    accepted = {field.name for field in fields(ConnectionConfig)} | set(ConnectionConfig._ALIAS_MAP)
    dialect = for_key("snowflake")
    url = parse_warehouse_url(SNOWFLAKE)
    for mode in ("OAUTH", "SSO", "STS", "KEY_FILE"):
        warehouse = profile(
            mode, SNOWFLAKE, client_id="c", token_url="https://idp/t", scope="s", key_file="/k"
        )
        presented = dialect.present(warehouse, "secret", url)
        assert set(presented.connect_args) <= accepted, mode


def test_a_duckdb_file_is_addressed_by_its_path(captured):
    connect("NONE", "jdbc:duckdb:/data/warehouse.duckdb")
    assert captured["url"].render_as_string() == "duckdb:////data/warehouse.duckdb"


# Engines


def test_the_engine_url_never_carries_the_secret(monkeypatch):
    monkeypatch.setenv("WH_SECRET", "s3cr3t")
    warehouse = profile("PASSWORD", POSTGRES, secret_var="WH_SECRET")
    engine = connection.build_warehouse_engine(config_for(warehouse))
    try:
        assert engine.url.password is None
        assert "s3cr3t" not in engine.url.render_as_string(hide_password=False)
        assert engine.url.query == {"sslmode": "require"}
    finally:
        engine.dispose()


def test_a_minted_credential_recycles_pooled_connections(monkeypatch):
    monkeypatch.setenv("WH_SECRET", "s")
    warehouse = profile(
        "OAUTH", POSTGRES, client_id="c", token_url="https://idp/t", secret_var="WH_SECRET"
    )
    engine = connection.build_warehouse_engine(config_for(warehouse))
    try:
        assert engine.pool._recycle == credentials.MINTED_CREDENTIAL_POOL_RECYCLE_SECONDS
    finally:
        engine.dispose()


def test_parsing_checks_the_profile_first():
    with pytest.raises(ConfigurationError, match="needs Region"):
        connection.build_warehouse_engine(config_for(profile("STS", POSTGRES)))


def test_no_warehouse_section():
    config = replace(config_for(profile("NONE", "jdbc:duckdb:w.duckdb")), warehouse=None)
    with pytest.raises(ConfigurationError, match="no Warehouse section"):
        connection.build_warehouse_engine(config)
    assert connection.is_single_writer(config) is False
    assert connection.is_in_memory(config) is False


@pytest.mark.parametrize(
    ("jdbc_url", "table_format", "single_writer", "in_memory"),
    [
        (POSTGRES, TableFormat.NATIVE, False, False),
        ("jdbc:duckdb:/data/warehouse.duckdb", TableFormat.NATIVE, True, False),
        ("jdbc:duckdb:", TableFormat.NATIVE, True, True),
        ("jdbc:duckdb:", TableFormat.ICEBERG, False, False),
    ],
)
def test_single_writer_and_in_memory(jdbc_url, table_format, single_writer, in_memory):
    mode = "PASSWORD" if jdbc_url == POSTGRES else "NONE"
    config = config_for(profile(mode, jdbc_url), table_format)
    assert connection.is_single_writer(config) is single_writer
    assert connection.is_in_memory(config) is in_memory


def test_an_unresolvable_warehouse_is_never_guessed_to_allow_many_writers():
    config = replace(
        config_for(profile("NONE", "jdbc:duckdb:")), warehouse=profile("NONE", "nonsense")
    )
    with pytest.raises(ConfigurationError):
        connection.is_single_writer(config)


def test_only_trino_has_a_catalog_to_verify():
    class Engine:
        class dialect:  # noqa: N801 - mimics Engine.dialect
            name = "postgresql"

    config = config_for(profile("PASSWORD", POSTGRES))
    assert connection.verify_iceberg_catalog(config, Engine()) is None


def test_dialect_names_and_defaults():
    postgres, duckdb = for_key("postgres"), for_key("duckdb")
    assert (postgres.spec.sqlalchemy_name, postgres.spec.per_task_format) == ("postgresql", True)
    assert duckdb.spec.per_task_format is False
    assert postgres.load_table_metadata(object(), "s", "t") is None
    assert postgres.cloning_storage_problem(CloningConfig()) is None
    databricks = for_key("databricks")
    assert databricks.create_table_clause() == "USING DELTA"
    assert databricks.audit_column_type("EC_ROW_HASH") == "VARCHAR(32)"


def test_databricks_sso_without_a_client_and_token_through_the_base(captured):
    connect("SSO", DATABRICKS, user="")
    assert captured["args"] == {
        "auth_type": "databricks-oauth",
        **for_key("databricks").session_connect_args,
    }
    connect("PASSWORD", "jdbc:snowflake://a.snowflakecomputing.com/?db=D", "pw")
    assert captured["url"].password == "pw"


def test_duckdb_iceberg_secrets():
    from etl_craft.dialects.warehouse.duckdb_iceberg import _catalog_secret, _storage_secret

    # Without a key pair, object storage uses the AWS credential chain.
    assert _storage_secret({}) == ["TYPE S3", "PROVIDER credential_chain"]
    assert _storage_secret({"s3_use_ssl": "yes", "s3_key_id": "k"}) == [
        "TYPE S3",
        "PROVIDER credential_chain",
        "USE_SSL true",
    ]
    assert _catalog_secret("TOKEN", {}, "t0k") == ["TOKEN 't0k'"]
    assert _catalog_secret("OAUTH", {"client_id": "c", "token_url": "u"}, "s") == [
        "CLIENT_ID 'c'",
        "CLIENT_SECRET 's'",
        "OAUTH2_SERVER_URI 'u'",
    ]


def test_duckdb_iceberg_attaches_with_a_token():
    from etl_craft.dialects.warehouse.duckdb_iceberg import DuckDBIcebergWarehouse

    class Cursor:
        def __init__(self):
            self.statements = []

        def execute(self, statement):
            self.statements.append(statement)

        def close(self):
            pass

    class Connection:
        def __init__(self):
            self.cursor_ = Cursor()

        def cursor(self):
            return self.cursor_

    conn = Connection()
    warehouse = profile(
        "TOKEN", "jdbc:duckdb:", catalog="lake", catalog_uri="http://c", iceberg_warehouse="s3://w/"
    )
    DuckDBIcebergWarehouse().on_connect(conn, warehouse, "t0k")
    statements = conn.cursor_.statements
    assert "CREATE OR REPLACE SECRET etl_craft_iceberg (TYPE ICEBERG, TOKEN 't0k')" in statements
    assert statements[-1] == (
        "ATTACH IF NOT EXISTS 's3://w/' AS lake (TYPE ICEBERG, ENDPOINT 'http://c', "
        "SECRET etl_craft_iceberg, ACCESS_DELEGATION_MODE 'none', READ_ONLY false)"
    )
    assert conn.begin() is None


def test_verify_iceberg_catalog_without_a_catalog_or_when_the_check_fails():
    from sqlalchemy.exc import OperationalError

    class Trino:
        class dialect:  # noqa: N801 - mimics Engine.dialect
            name = "trino"

        def connect(self):
            raise OperationalError("SELECT", {}, Exception("unreachable"))

    no_catalog = replace(
        config_for(profile("SSO", TRINO)),
        warehouse=profile("SSO", "jdbc:trino://t:8080/"),
    )
    assert connection.verify_iceberg_catalog(no_catalog, Trino()) is None
    problem = connection.verify_iceberg_catalog(config_for(profile("SSO", TRINO)), Trino())
    assert problem.startswith("could not check whether catalog 'iceberg' is an Iceberg catalog")


@pytest.mark.parametrize(
    ("key", "params", "message"),
    [
        ("postgres", {"EXTERNAL_LOCATION": "s3://x"}, "EXTERNAL_LOCATION does not apply to"),
        ("duckdb_iceberg", {"EXTERNAL_LOCATION": "s3://x"}, "storage parameters here: none"),
        (
            "snowflake",
            {"EXTERNAL_VOLUME": "v", "BASE_LOCATION": "b"},
            "EXTERNAL_VOLUME, BASE_LOCATION",
        ),
        (
            "snowflake_iceberg",
            {"EXTERNAL_LOCATION": "s3://x"},
            "here: BASE_LOCATION, CATALOG, EXTERNAL_VOLUME",
        ),
        ("databricks", {"EXTERNAL_LOCATION": "s3://x", "CATALOG": "c"}, "CATALOG does not apply"),
    ],
)
def test_storage_parameters_a_warehouse_would_ignore_are_refused(key, params, message):
    problem = for_key(key).unsupported_storage_problem(params)
    assert problem is not None and message in problem


@pytest.mark.parametrize(
    ("key", "params"),
    [
        ("postgres", {"EXTERNAL_LOCATION": "  "}),
        ("databricks_iceberg", {"EXTERNAL_LOCATION": "s3://x"}),
        ("trino_iceberg", {"EXTERNAL_LOCATION": "s3://x"}),
        ("snowflake_iceberg", {"EXTERNAL_VOLUME": "v", "BASE_LOCATION": "b"}),
    ],
)
def test_storage_parameters_that_apply(key, params):
    assert for_key(key).unsupported_storage_problem(params) is None


def test_a_trino_location_with_a_quote_is_refused():
    problem = for_key("trino_iceberg").task_storage_problem({"EXTERNAL_LOCATION": "s3://a'b"})
    assert problem == 'EXTERNAL_LOCATION must not contain a quote: "s3://a\'b"'


@pytest.mark.parametrize("kind", [d.spec.key for d in all_dialects() if d.spec.key != "generic"])
def test_joined_updates_use_the_warehouse_write_strategy(kind):
    dialect = for_key(kind)
    assignments = {"name": "COALESCE(s.name, t.name)", "EC_UPDATED_BY": ":user"}
    sql = dialect.update_from_stage(
        "db.s.people", "stage", ("id", "region"), assignments, "t.live = 'Y'"
    )
    match = "t.id = s.id AND t.region = s.region"
    values = "name = COALESCE(s.name, t.name), EC_UPDATED_BY = :user"
    if kind.startswith("databricks") or kind == "trino_iceberg":
        assert sql == (
            f"MERGE INTO db.s.people t USING stage s ON {match} "
            f"WHEN MATCHED AND (t.live = 'Y') THEN UPDATE SET {values}"
        )
    else:
        assert (
            sql
            == f"UPDATE db.s.people t SET {values} FROM stage s WHERE {match} AND (t.live = 'Y')"
        )


def test_postgres_prepares_composite_merge_keys_and_stage_statistics():
    assert for_key("postgres").prepare_update_stage("stage", ("id", "region")) == (
        "CREATE INDEX ON stage (id, region)",
        "ANALYZE stage",
    )
    assert for_key("duckdb").prepare_update_stage("stage", ("id",)) == ()


@pytest.mark.parametrize(
    ("source", "target", "same"),
    [
        ("VARCHAR(20)", "VARCHAR(134217728)", True),
        ("ARRAY(VARCHAR(20))", "ARRAY(VARCHAR(134217728))", True),
        ("NUMBER(12,2)", "NUMBER(12,3)", False),
        ("TIMESTAMP_NTZ(6)", "TIMESTAMP_NTZ(9)", False),
        ("ARRAY(VARCHAR(20))", "ARRAY(NUMBER(12,2))", False),
    ],
)
def test_snowflake_iceberg_type_comparison_ignores_only_string_bounds(source, target, same):
    assert for_key("snowflake_iceberg").same_column_type(source, target) == same
    assert for_key("snowflake").same_column_type(source, target) == (source == target)


@pytest.mark.parametrize(
    "key, data_type, expected",
    [
        ("postgres", "BIGINT", True),
        ("duckdb", "BIGINT", True),
        ("databricks", "bigint", True),
        ("trino_iceberg", "bigint", True),
        ("snowflake", "NUMBER(38,0)", True),
        ("snowflake_iceberg", "NUMBER(19, 0)", True),
        ("snowflake", "NUMBER(38,2)", False),
        ("postgres", "INTEGER", False),
        ("snowflake_iceberg", "VARCHAR", False),
    ],
)
def test_task_run_id_accepts_signed_bigint_representations(key, data_type, expected):
    assert for_key(key).is_bigint_type(data_type) is expected


@pytest.mark.parametrize("key", ["postgres", "duckdb"])
def test_failed_session_setup_closes_the_cursor_without_committing(key):
    from unittest.mock import Mock

    conn = Mock()
    conn.cursor.return_value.execute.side_effect = RuntimeError("setup failed")
    with pytest.raises(RuntimeError, match="setup failed"):
        for_key(key).on_connect(conn, None, "")
    conn.cursor.return_value.close.assert_called_once()
    conn.commit.assert_not_called()


@pytest.mark.parametrize(
    ("key", "secure", "exists", "statement"),
    [
        ("postgres", False, True, "CREATE OR REPLACE VIEW s.v AS SELECT 1"),
        (
            "postgres",
            True,
            True,
            "CREATE OR REPLACE VIEW s.v WITH (security_barrier = true) AS SELECT 1",
        ),
        ("duckdb", False, False, "CREATE OR REPLACE VIEW s.v AS SELECT 1"),
        ("trino_iceberg", False, True, "CREATE OR REPLACE VIEW s.v AS SELECT 1"),
        ("snowflake", False, True, "CREATE OR REPLACE VIEW s.v COPY GRANTS AS SELECT 1"),
        (
            "snowflake_iceberg",
            True,
            False,
            "CREATE OR REPLACE SECURE VIEW s.v COPY GRANTS AS SELECT 1",
        ),
        ("databricks", False, False, "CREATE VIEW s.v AS SELECT 1"),
        ("databricks_iceberg", False, True, "ALTER VIEW s.v AS SELECT 1"),
    ],
)
def test_a_view_is_replaced_with_its_grants_kept(key, secure, exists, statement):
    assert for_key(key).view_ddl("s.v", "SELECT 1", secure=secure, exists=exists) == statement


@pytest.mark.parametrize(
    ("key", "secure", "refusal"),
    [
        ("duckdb_iceberg", False, "DuckDB.*cannot create views.*use OVERWRITE_TABLE"),
        ("duckdb", True, "has no secure views; set SECURE_VIEW to false"),
        ("trino_iceberg", True, "has no secure views"),
        ("databricks", True, "has no secure views"),
    ],
)
def test_a_view_the_warehouse_cannot_create_is_refused(key, secure, refusal):
    with pytest.raises(HandlerError, match=refusal):
        for_key(key).view_ddl("s.v", "SELECT 1", secure=secure, exists=False)


@pytest.mark.parametrize(
    "key,jdbc,auth,expected",
    [
        ("databricks", DATABRICKS, "TOKEN", {"session_configuration": {"timezone": "UTC"}}),
        (
            "snowflake",
            SNOWFLAKE,
            "TOKEN",
            {
                "timezone": "UTC",
                "session_parameters": {
                    "TIMESTAMP_OUTPUT_FORMAT": 'YYYY-MM-DD"T"HH24:MI:SS.FF6',
                    "QUERY_TAG": "attempt-tag",
                },
            },
        ),
        ("trino_iceberg", TRINO, "PASSWORD", {"timezone": "UTC", "source": "attempt-tag"}),
    ],
)
def test_session_options_and_fencing_tags_are_negotiated_at_login(
    captured, key, jdbc, auth, expected, monkeypatch
):
    from copy import deepcopy

    dialect = for_key(key)
    defaults = deepcopy(dialect.session_connect_args)
    monkeypatch.setattr(dialect, "session_connect_args", deepcopy(defaults))
    warehouse = profile(auth, jdbc)
    tag = dialect.session_tag_args("attempt-tag")
    connection.warehouse_creator(
        dialect, warehouse, "test-credential", parse_warehouse_url(jdbc), tag
    )()
    assert dialect.session_sql is None
    assert {name: captured["args"][name] for name in expected} == expected
    for value in captured["args"].values():
        if isinstance(value, dict):
            value.clear()
    assert dialect.session_connect_args == defaults


def test_task_engines_skip_checkout_pings():
    warehouse = profile("NONE", "jdbc:duckdb:warehouse.duckdb")
    with connection.warehouse_task():
        engine = connection.build_warehouse_engine(config_for(warehouse))
        try:
            assert engine.pool._pre_ping is False
        finally:
            engine.dispose()


def test_snowflake_keeps_login_isolation_without_a_setup_statement():
    engine = connection.build_warehouse_engine(config_for(profile("TOKEN", SNOWFLAKE)))
    try:
        assert engine.dialect._on_connect_isolation_level is None
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "extra,jdbc",
    [
        ("duckdb", "jdbc:duckdb:warehouse.duckdb"),
        ("trino", TRINO),
        ("snowflake", SNOWFLAKE),
        ("databricks", DATABRICKS),
    ],
)
def test_missing_warehouse_driver_names_project_extra_and_remedy(extra, jdbc, monkeypatch):
    from sqlalchemy.exc import NoSuchModuleError

    config = replace(
        config_for(profile("NONE", "jdbc:duckdb:warehouse.duckdb")),
        warehouse=profile("NONE", jdbc),
        project="missing_driver_project",
    )

    def missing_driver(*args, **kwargs):
        raise NoSuchModuleError(extra)

    monkeypatch.setattr(connection, "create_engine", missing_driver)
    with pytest.raises(ConfigurationError) as caught:
        connection.build_warehouse_engine(config)
    message = str(caught.value)
    assert "missing_driver_project" in message
    assert f"{extra} warehouse" in message and f"Install etl-craft[{extra}]" in message


def test_snowflake_connections_state_what_the_driver_warns_about():
    from snowflake.connector._internal.logout_config_mapping import LogoutConfig

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        LogoutConfig.from_kwargs(dict(for_key("snowflake").session_connect_args))
