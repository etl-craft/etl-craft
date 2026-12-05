"""Declared script credentials resolve without exposing provider values."""

from types import SimpleNamespace

import pytest

from etl_craft.config import SourceConfig
from etl_craft.core.enums import SecretsSource
from etl_craft.core.errors import PermanentError, PermissionDeniedError

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("provider", [SecretsSource.ENVIRONMENT, SecretsSource.FILE])
def test_declared_secret_and_refusals(tmp_path, monkeypatch, provider):
    from etl_craft.handlers.task_secrets import resolve
    from etl_craft.scripting import ScriptTask

    value = "private-value-that-must-not-escape"
    path = tmp_path / "provider.env"
    path.write_text("SOURCE_TOKEN=" + value + "\n")
    monkeypatch.setenv("SOURCE_TOKEN", value)
    task = SimpleNamespace(
        config=SimpleNamespace(
            source=SourceConfig(provider, str(path)), task_secrets=("SOURCE_TOKEN", "MISSING")
        ),
        pipeline_code="P",
        task_code="load",
        task_params={"SECRETS": "SOURCE_TOKEN"},
    )
    values = resolve(task)
    task._secret_values = values
    task._secret_provider = None
    assert ScriptTask.secret(task, "SOURCE_TOKEN") == value
    for name in ("NOT_DECLARED", "MISSING"):
        changed = (
            task
            if name == "NOT_DECLARED"
            else SimpleNamespace(**(vars(task) | {"task_params": {"SECRETS": "MISSING"}}))
        )
        with pytest.raises(PermanentError) as error:
            ScriptTask.secret(changed, name) if name == "NOT_DECLARED" else resolve(changed)
        assert all(part in str(error.value) for part in ("P.load", name, str(provider)))
        assert value not in str(error.value)


def test_validation_refuses_literal_undeclared_name(tmp_path, monkeypatch):
    from etl_craft.handlers.task_secrets import problems

    monkeypatch.setenv("SOURCE_TOKEN", "private-example")
    task = SimpleNamespace(
        config=SimpleNamespace(
            source=SourceConfig(SecretsSource.ENVIRONMENT),
            task_secrets=("SOURCE_TOKEN", "LARGE_TOKEN"),
        ),
        pipeline_code="P",
        task_code="load",
        task_params={"SECRETS": "SOURCE_TOKEN"},
    )
    path = tmp_path / "load.py"
    path.write_text('def run(task):\n    return task.secret("OTHER_TOKEN")\n')
    with pytest.raises(PermanentError, match=r"P.load.*OTHER_TOKEN.*ENVIRONMENT.*SECRETS"):
        problems(task, path)


def test_provider_payload_is_bounded_without_echoing_values(monkeypatch):
    from etl_craft.handlers.task_secrets import resolve

    monkeypatch.setenv("LARGE_TOKEN", "x" * (1024 * 1024))
    task = SimpleNamespace(
        config=SimpleNamespace(
            source=SourceConfig(SecretsSource.ENVIRONMENT),
            task_secrets=("SOURCE_TOKEN", "LARGE_TOKEN"),
        ),
        pipeline_code="P",
        task_code="load",
        task_params={"SECRETS": "LARGE_TOKEN"},
    )
    with pytest.raises(PermanentError, match=r"P.load.*ENVIRONMENT.*1 MiB.*reduce") as error:
        resolve(task)
    assert "xxxxx" not in str(error.value)


def test_channel_agent_claim_never_reads_task_secret_declaration():
    from etl_craft.core.enums import Handler
    from etl_craft.services.operations.task_secrets import for_claim

    task = SimpleNamespace(
        handler=Handler.ALERT,
        pipeline_code="P",
        task_code="notify",
        task_params={"ALERT_CHANNEL": "ops", "SECRETS": "not a variable declaration"},
    )
    assert for_claim(SimpleNamespace(), task) == {}


@pytest.mark.parametrize(
    "written", ["hunter2!", "SOURCE_USER=alice", "postgres://u:p@host/db", "A|A", "token value"]
)
def test_declarations_carry_only_variable_names_so_the_catalog_publishes_no_value(written):
    from etl_craft.core.task_secrets import declared

    assert declared({"SECRETS": "SOURCE_USER|SOURCE_PASSWORD"}, "P.load") == (
        "SOURCE_USER",
        "SOURCE_PASSWORD",
    )
    with pytest.raises(PermanentError, match="never values") as error:
        declared({"SECRETS": written}, "P.load")
    assert written not in str(error.value)


@pytest.mark.parametrize("provider", [SecretsSource.ENVIRONMENT, SecretsSource.FILE])
@pytest.mark.parametrize(
    "name",
    [
        "ENGINE_PASSWORD",
        "WAREHOUSE_SECRET",
        "STORE_SECRET",
        "PRIVACY_HMAC",
        "ETL_CRAFT_TOKEN",
        "AWS_SECRET_KEY",
    ],
)
def test_script_cannot_resolve_credentials_outside_the_host_list(
    tmp_path, monkeypatch, provider, name
):
    from etl_craft.handlers import task_secrets

    path = tmp_path / "provider.env"
    path.write_text(f"{name}=synthetic-sentinel\n")
    monkeypatch.setenv(name, "synthetic-sentinel")
    calls = []
    monkeypatch.setattr(task_secrets, "resolve_named_secret", lambda *args: calls.append(args))
    task = SimpleNamespace(
        config=SimpleNamespace(
            source=SourceConfig(provider, str(path)),
            task_secrets=("SOURCE_PASSWORD",),
        ),
        pipeline_code="P",
        task_code="load",
        task_params={"SECRETS": name},
    )
    with pytest.raises(
        PermissionDeniedError, match=rf"P.load.*{name}.*host-owned.*SOURCE_PASSWORD"
    ):
        task_secrets.resolve(task)
    assert not calls


@pytest.mark.parametrize(
    "name",
    ["ENGINE_UAT_SECRET", "ARTIFACT_KEY", "PRIVACY_KEY", "ETL_CRAFT_TOKEN", "SOURCE_PASSWORD"],
)
def test_host_connector_refuses_reserved_or_duplicate_allowlist_entries(tmp_path, name):
    from etl_craft.config import parse_config
    from etl_craft.core.errors import ConfigurationError

    listed = [name, name] if name == "SOURCE_PASSWORD" else [name]
    raw = {
        "Secrets": {"Source_type": "ENVIRONMENT", "Profile": "dev", "Task_secrets": listed},
        "Engine": {
            "dev": {"Jdbc_url": "jdbc:sqlite:engine.db", "Schema": "main"},
            "uat": {
                "Jdbc_url": "jdbc:postgresql://engine/dw",
                "User": "owner",
                "Auth_mode": "PASSWORD",
                "Secret": "ENGINE_SECRET",
            },
        },
        "Object_stores": {
            "artifacts": {
                "Auth_mode": "KEYS",
                "Access_key_id": "ARTIFACT_KEY",
                "Secret_access_key": "ARTIFACT_SECRET",
            },
        },
        "Privacy": {"Hmac_secret": "PRIVACY_KEY"},
    }
    with pytest.raises(ConfigurationError, match=rf"Task_secrets.*{name}"):
        parse_config(raw, tmp_path / "craft-connector.yml")


def test_task_allowlist_selects_the_host_profile(tmp_path, monkeypatch):
    from etl_craft.config import parse_config
    from etl_craft.handlers.task_secrets import resolve

    mock = {
        "Secrets": {
            "Source_type": "ENVIRONMENT",
            "Profile": "SELECTED_ENV",
            "dev": {"Task_secrets": ["SOURCE_PASSWORD"]},
            "prod": {"Task_secrets": []},
        },
        "Engine": {
            "dev": {"Jdbc_url": "jdbc:sqlite:dev.db", "Schema": "main"},
            "prod": {"Jdbc_url": "jdbc:sqlite:prod.db", "Schema": "main"},
        },
    }
    monkeypatch.setenv("SOURCE_PASSWORD", "synthetic-source-value")
    monkeypatch.setenv("SELECTED_ENV", "dev")
    task = SimpleNamespace(
        config=parse_config(mock, tmp_path / "craft-connector.yml"),
        pipeline_code="P",
        task_code="load",
        task_params={"SECRETS": "SOURCE_PASSWORD"},
    )
    assert resolve(task) == {"SOURCE_PASSWORD": "synthetic-source-value"}

    monkeypatch.setenv("SELECTED_ENV", "prod")
    task.config = parse_config(mock, tmp_path / "craft-connector.yml")
    with pytest.raises(PermissionDeniedError, match=r"SOURCE_PASSWORD.*host-owned"):
        resolve(task)


@pytest.mark.parametrize("name", ["ENGINE_PASSWORD", "AWS_SECRET_KEY", "SOURCE_PASSWORD"])
def test_publish_and_runtime_use_the_hosts_allowlist(tmp_path, monkeypatch, name):
    import yaml

    from etl_craft.config import load_config
    from etl_craft.config.project import project_config
    from etl_craft.engine.project_files import collect
    from etl_craft.handlers import task_secrets
    from etl_craft.services.operations.bundles import PublishBundle, check_upload

    bundle = tmp_path / "bundle"
    metadata = bundle / "config"
    metadata.mkdir(parents=True)
    host_file = tmp_path / "craft-connector.yml"
    bundle_file = bundle / "craft-connector.yml"
    config = {
        "Secrets": {"Source_type": "ENVIRONMENT", "Task_secrets": ["SOURCE_PASSWORD"]},
        "Engine": {"dev": {"Jdbc_url": "jdbc:sqlite:engine.db", "Schema": "main"}},
    }
    host_file.write_text(yaml.safe_dump(config, sort_keys=False))
    config["Secrets"]["Task_secrets"] = [] if name == "SOURCE_PASSWORD" else [name]
    config["Secrets"]["Channel_secrets"] = ["BUNDLE_CHANNEL"]
    bundle_file.write_text(yaml.safe_dump(config, sort_keys=False))
    (metadata / "task_parameters.csv").write_text(
        f"PIPELINE_CODE,TASK_CODE,PARAMETER_NAME,PARAMETER_VALUE\nP,load,SECRETS,{name}\n"
    )
    monkeypatch.setenv(name, "synthetic-source-value")
    host = load_config(host_file)
    context = SimpleNamespace(config=host, project="")
    request = PublishBundle(files=collect(bundle))
    script = SimpleNamespace(
        config=project_config(host, bundle_file),
        pipeline_code="P",
        task_code="load",
        task_params={"SECRETS": name},
    )
    if name == "SOURCE_PASSWORD":
        check_upload(context, request)
        assert task_secrets.resolve(script) == {name: "synthetic-source-value"}
    else:
        calls = []
        monkeypatch.setattr(task_secrets, "resolve_named_secret", lambda *args: calls.append(args))
        with pytest.raises(PermissionDeniedError, match=rf"{name}.*host-owned.*SOURCE_PASSWORD"):
            check_upload(context, request)
        with pytest.raises(PermissionDeniedError, match=rf"{name}.*host-owned.*SOURCE_PASSWORD"):
            task_secrets.resolve(script)
        assert not calls
    with pytest.raises(PermissionDeniedError, match=r"BUNDLE_CHANNEL.*Channel_secrets"):
        task_secrets.resolve_names(script.config, ("BUNDLE_CHANNEL",), "channel c", channel=True)
