"""Registered account lifecycle and credential-proven CLI actions on both Engine DBs."""

import io
import json
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import yaml
from sqlalchemy import text

from etl_craft.cli import main
from etl_craft.core.actor import SYSTEM_ACTOR, Actor, ActorKind, acting_as
from etl_craft.core.enums import AccountKind, ActionName, ActionOutcome, ApiRole, YesNo
from etl_craft.core.errors import PermissionDeniedError, UsageError
from etl_craft.services import credentials
from etl_craft.services.oidc import IdentityClaims
from etl_craft.services.operations import OperationContext, accounts, sessions, tokens
from fixtures.actions import act

PASSWORD = "correct horse battery"


@pytest.fixture
def project(empty_engine_db, tmp_path, monkeypatch, cli_logging):
    from etl_craft.engine.schema import init_db

    db = empty_engine_db
    init_db(db.engine)
    profile = db.config.engine
    block = {"Jdbc_url": profile.jdbc_url, "Schema": profile.schema or "main"}
    if profile.auth_mode != "NONE":
        block.update(User=profile.user, Auth_mode=profile.auth_mode, Secret=profile.secret_var)
    path = tmp_path / "craft-connector.yml"
    path.write_text(
        yaml.safe_dump(
            {
                "Secrets": {"Source_type": "ENVIRONMENT"},
                "Orchestration": {"Project": "default"},
                "Engine": {"dev": block},
                "Artifacts": {"Store": (tmp_path / "artifacts").as_uri()},
            },
            sort_keys=False,
        )
    )
    monkeypatch.setenv("ETL_CRAFT_CONFIG", str(path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "person"))
    monkeypatch.delenv("ETL_CRAFT_TOKEN", raising=False)
    ctx = OperationContext(db.engine, db.config, SYSTEM_ACTOR)
    act(
        replace(ctx, provisioning=True),
        ActionName.ACCOUNT_ADD,
        name="owner",
        role=ApiRole.ADMIN,
        password=PASSWORD,
        recovery=True,
    )
    return replace(ctx, actor=Actor("owner", ActorKind.USER), role=ApiRole.ADMIN)


def user(ctx, name="alice", subject=None):
    act(
        ctx,
        ActionName.ACCOUNT_ADD,
        name=name,
        role=ApiRole.VIEWER,
        oidc_subject=subject,
        password=None if subject else PASSWORD,
    )


def test_sessions_expire_revoke_and_follow_current_account_roles(project):
    ctx = project
    user(ctx)
    with pytest.raises(UsageError, match="sign-in refused"):
        act(ctx, ActionName.LOGIN, name="alice", password="wrong")
    created = act(ctx, ActionName.LOGIN, name="alice", password=PASSWORD)
    assert tokens.authenticate(ctx, created.access_token).name == "alice"
    assert created.metadata.expires_at <= datetime.now(UTC) + timedelta(hours=12)
    act(ctx, ActionName.ACCOUNT_SET_ROLE, name="alice", role=ApiRole.OPERATOR)
    assert tokens.authenticate(ctx, created.access_token).role == ApiRole.OPERATOR
    act(ctx, ActionName.ACCOUNT_RESET_PASSWORD, name="alice", password="new password for alice")
    assert tokens.authenticate(ctx, created.access_token) is None
    with pytest.raises(UsageError):
        act(ctx, ActionName.LOGIN, name="alice", password=PASSWORD)
    other = act(ctx, ActionName.LOGIN, name="alice", password="new password for alice")
    act(ctx, ActionName.LOGOUT, token=other.access_token)
    assert tokens.authenticate(ctx, other.access_token) is None
    last = act(ctx, ActionName.LOGIN, name="alice", password="new password for alice")
    act(ctx, ActionName.ACCOUNT_DISABLE, name="alice")
    assert tokens.authenticate(ctx, last.access_token) is None
    with pytest.raises(UsageError):
        act(ctx, ActionName.LOGIN, name="alice", password="new password for alice")
    assert any(
        a.name == "alice" and a.active_flag == YesNo.NO
        for a in act(ctx, ActionName.ACCOUNT_LIST).accounts
    )


def test_sso_requires_a_registered_active_user(project):
    ctx = project
    with pytest.raises(UsageError, match="no active registered"):
        sessions.sign_in_subject(ctx, IdentityClaims("external-id"))
    user(ctx, subject="external-id")
    session = sessions.sign_in_subject(ctx, IdentityClaims("external-id"))
    assert tokens.authenticate(ctx, session.access_token).name == "alice"
    act(ctx, ActionName.ACCOUNT_DISABLE, name="alice")
    with pytest.raises(UsageError, match="no active registered"):
        sessions.sign_in_subject(ctx, IdentityClaims("external-id"))


def binding(ctx, *, allow=True):
    auth = replace(ctx.config.auth, oidc_bind_by_email=allow)
    return replace(ctx, config=replace(ctx.config, auth=auth))


def invited(ctx, email="a@example.com"):
    act(ctx, ActionName.ACCOUNT_ADD, name="alice", role=ApiRole.VIEWER, email=email)


def row(ctx, name="alice"):
    with ctx.engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT OIDC_SUBJECT AS subject, EMAIL AS email, FIRST_NAME AS first_name, "
                "LAST_NAME AS last_name FROM CFG_ACCOUNTS WHERE ACCOUNT_NAME=:n"
            ),
            {"n": name},
        ).one()


def test_a_first_sso_sign_in_binds_the_account_registered_with_its_verified_email(project):
    ctx = binding(project)
    invited(ctx)
    claims = IdentityClaims("sub-1", (), "A@Example.com", True, "Ada", "Lovelace")
    session = sessions.sign_in_subject(ctx, claims)
    assert tokens.authenticate(ctx, session.access_token).name == "alice"
    found = row(ctx)
    assert (found.subject, found.first_name, found.last_name) == ("sub-1", "Ada", "Lovelace")
    assert sessions.sign_in_subject(ctx, claims)  # the next sign-in matches by subject


def test_binding_by_email_refuses_what_it_cannot_trust(project):
    ctx = binding(project)
    invited(ctx)
    refused = (
        (ctx, IdentityClaims("s", (), "a@example.com", False)),  # the issuer did not verify it
        (ctx, IdentityClaims("s", (), "other@example.com", True)),  # no account has it
        (ctx, IdentityClaims("s")),  # no email at all
        (binding(ctx, allow=False), IdentityClaims("s", (), "a@example.com", True)),  # switched off
    )
    for caller, claims in refused:
        with pytest.raises(UsageError, match="no active registered"):
            sessions.sign_in_subject(caller, claims)
    assert row(ctx).subject is None
    user(ctx, "bob", "bob-sub")
    act(ctx, ActionName.ACCOUNT_ADD, name="carol", role=ApiRole.VIEWER, email="a@example.com")
    with pytest.raises(UsageError, match="no active registered"):  # two accounts share the email
        sessions.sign_in_subject(ctx, IdentityClaims("s2", (), "a@example.com", True))


def test_an_sso_sign_in_refreshes_names_and_only_a_verified_email(project):
    ctx = project
    user(ctx, subject="sub-1")
    sessions.sign_in_subject(ctx, IdentityClaims("sub-1", (), "x@example.com", False, "Al", "Ice"))
    found = row(ctx)
    assert (found.email, found.first_name, found.last_name) == (None, "Al", "Ice")
    sessions.sign_in_subject(ctx, IdentityClaims("sub-1", (), "x@example.com", True))
    assert row(ctx).email == "x@example.com"
    alice = replace(ctx, actor=Actor("alice", ActorKind.USER), role=ApiRole.VIEWER)
    who = act(alice, ActionName.WHOAMI, project=None)
    assert (who.first_name, who.last_name, who.email) == ("Al", "Ice", "x@example.com")


def test_an_account_edits_its_own_names_only_when_the_deployment_allows_it(project):
    ctx = project
    user(ctx)
    alice = replace(ctx, actor=Actor("alice", ActorKind.USER), role=ApiRole.VIEWER)
    with pytest.raises(UsageError, match=r"Auth\.Names_editable"):
        act(alice, ActionName.ACCOUNT_SETTINGS, first_name="Al")
    assert row(ctx).first_name is None
    auth = replace(ctx.config.auth, names_editable=True)
    allowed = replace(alice, config=replace(ctx.config, auth=auth))
    act(allowed, ActionName.ACCOUNT_SETTINGS, first_name=" Al ", last_name="Ice")
    found = row(ctx)
    assert (found.first_name, found.last_name) == ("Al", "Ice")
    who = act(allowed, ActionName.WHOAMI, project=None)
    assert who.names_editable is True
    assert act(alice, ActionName.WHOAMI, project=None).names_editable is False
    with pytest.raises(UsageError, match="at most 128"):
        act(allowed, ActionName.ACCOUNT_SETTINGS, first_name="x" * 129)


def test_the_cli_invites_by_email_without_asking_for_a_password(project, monkeypatch, capsys):
    ctx = project
    service = act(ctx, ActionName.TOKEN_CREATE, name="automation", role=ApiRole.ADMIN)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", service.token)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)  # a prompt would be refused
    argv = ["account", "add", "--name", "ada", "--role", "VIEWER", "--email", "ada@example.com"]
    assert main([*argv, "--no-password"]) == 0
    capsys.readouterr()
    found = row(ctx, "ada")
    assert found.email == "ada@example.com" and found.subject is None
    with ctx.engine.connect() as conn:
        hash_ = conn.execute(
            text("SELECT PASSWORD_HASH FROM CFG_ACCOUNTS WHERE ACCOUNT_NAME='ada'")
        ).scalar_one()
    assert hash_ is None


def test_a_subject_held_by_a_disabled_account_is_refused_cleanly_not_as_a_server_error(project):
    ctx = binding(project)
    user(ctx, "old", "sub-1")
    act(ctx, ActionName.ACCOUNT_DISABLE, name="old")
    invited(ctx)
    with pytest.raises(UsageError, match="no active registered"):
        sessions.sign_in_subject(ctx, IdentityClaims("sub-1", (), "a@example.com", True))
    assert row(ctx).subject is None


def test_the_issuer_fills_an_empty_name_but_not_over_a_name_the_account_may_edit(project):
    ctx = project
    user(ctx, subject="sub-1")
    sessions.sign_in_subject(ctx, IdentityClaims("sub-1", (), None, False, "Al", "Ice"))
    editable = replace(
        ctx, config=replace(ctx.config, auth=replace(ctx.config.auth, names_editable=True))
    )
    with acting_as(SYSTEM_ACTOR), ctx.engine.begin() as conn:
        conn.execute(text("UPDATE CFG_ACCOUNTS SET FIRST_NAME='Alice' WHERE ACCOUNT_NAME='alice'"))
    sessions.sign_in_subject(editable, IdentityClaims("sub-1", (), None, False, "Al", "Ice"))
    assert row(ctx).first_name == "Alice"  # the account's own edit stands
    sessions.sign_in_subject(ctx, IdentityClaims("sub-1", (), None, False, "Al", "Ice"))
    assert row(ctx).first_name == "Al"  # where names are not editable the issuer decides


def test_a_name_longer_than_a_column_is_refused_at_registration(project):
    with pytest.raises(UsageError, match="first_name expected at most 128"):
        act(
            project,
            ActionName.ACCOUNT_ADD,
            name="bob",
            role=ApiRole.VIEWER,
            email="b@x.test",
            first_name="x" * 129,
        )


def test_account_controls_require_a_proven_admin(project):
    ctx = project
    with pytest.raises(PermissionDeniedError, match="ADMIN role is required"):
        act(replace(ctx, role=None), ActionName.ACCOUNT_LIST)
    with pytest.raises(PermissionDeniedError, match="ADMIN role is required"):
        act(replace(ctx, role=ApiRole.VIEWER), ActionName.ACCOUNT_DISABLE, name="owner")
    with pytest.raises(UsageError, match="active admin already exists"):
        act(
            ctx,
            ActionName.ACCOUNT_ADD,
            name="recovery",
            role=ApiRole.ADMIN,
            password=PASSWORD,
            recovery=True,
        )
    with pytest.raises(UsageError, match="already exists"):
        act(ctx, ActionName.ACCOUNT_ADD, name="owner", role=ApiRole.ADMIN, password=PASSWORD)
    with pytest.raises(UsageError, match="not found"):
        act(ctx, ActionName.ACCOUNT_SET_ROLE, name="missing", role=ApiRole.VIEWER)


def test_cli_password_login_whoami_env_precedence_and_logout(project, monkeypatch, capsys):
    ctx = project
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "owner")
    monkeypatch.setattr("getpass.getpass", lambda _: PASSWORD)
    assert main(["login"]) == 0
    assert "Signed in as owner" in capsys.readouterr().out
    key = credentials.database_key(ctx.engine, ctx.config.engine.schema)
    value = credentials.read_session(key)
    assert value and tokens.authenticate(ctx, value)
    assert main(["whoami", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "owner"
    # A token in the environment wins over the saved session, and a bad one is named.
    monkeypatch.setenv("ETL_CRAFT_TOKEN", "invalid")
    assert main(["whoami"]) == 3
    assert "ETL_CRAFT_TOKEN is not an active token for" in capsys.readouterr().err
    monkeypatch.setenv("ETL_CRAFT_TOKEN", "")
    assert main(["whoami"]) == 3
    assert "ETL_CRAFT_TOKEN is set but empty" in capsys.readouterr().err
    monkeypatch.delenv("ETL_CRAFT_TOKEN")
    assert main(["logout"]) == 0
    assert tokens.authenticate(ctx, value) is None
    assert credentials.read_session(key) is None
    capsys.readouterr()
    assert main(["whoami"]) == 3
    assert "run `etl-craft login`" in capsys.readouterr().err


def test_cli_login_takes_its_password_from_a_pipe_without_a_terminal(project, monkeypatch, capsys):
    import io

    ctx = project
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    assert main(["login", "--name", "owner", "--password-stdin"]) == 0
    assert "Signed in as owner" in capsys.readouterr().out
    key = credentials.database_key(ctx.engine, ctx.config.engine.schema)
    value = credentials.read_session(key)
    assert value and tokens.authenticate(ctx, value).name == "owner"
    monkeypatch.setattr("sys.stdin", io.StringIO("wrong password\n"))
    assert main(["login", "--name", "owner", "--password-stdin"]) == 2
    assert "sign-in refused" in capsys.readouterr().err
    with ctx.engine.connect() as conn:
        audited = conn.execute(text("SELECT ARGUMENTS AS arguments FROM AUD_ACTIONS")).scalars()
        assert not any(PASSWORD in str(arguments) for arguments in audited)


def test_cli_login_refuses_a_terminal_and_a_lone_flag(project, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    assert main(["login", "--name", "owner", "--password-stdin"]) == 2
    assert "requires piped stdin and --name" in capsys.readouterr().err
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert main(["login", "--password-stdin"]) == 2
    assert "requires piped stdin and --name" in capsys.readouterr().err
    assert main(["login", "--name", "owner"]) == 2
    assert "requires --password-stdin" in capsys.readouterr().err


def test_session_expiry_is_enforced_on_the_next_command(project, capsys):
    ctx = project
    session = act(ctx, ActionName.LOGIN, name="owner", password=PASSWORD)
    credentials.store_session(
        credentials.database_key(ctx.engine, ctx.config.engine.schema), session.access_token
    )
    from etl_craft.core.actor import acting_as

    with acting_as(ctx.actor), ctx.engine.begin() as conn:
        conn.execute(
            text("UPDATE CFG_API_TOKENS SET EXPIRES_AT=:expired"),
            {"expired": datetime.now(UTC) - timedelta(seconds=1)},
        )
    assert main(["whoami"]) == 3
    assert "no signed-in account" in capsys.readouterr().err
    assert main(["logout"]) == 0


def test_account_cli_and_local_recovery(project, monkeypatch, capsys):
    ctx = project
    service = act(ctx, ActionName.TOKEN_CREATE, name="automation", role=ApiRole.ADMIN)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", service.token)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda _: PASSWORD)
    assert main(["account", "add", "--name", "alice", "--role", "VIEWER"]) == 0
    capsys.readouterr()
    assert main(["account", "set-role", "--name", "alice", "--role", "OPERATOR"]) == 0
    assert "alice" in capsys.readouterr().out
    assert main(["account", "reset-password", "--name", "alice"]) == 0
    assert main(["account", "disable", "--name", "alice"]) == 0
    capsys.readouterr()
    # The owner cannot disable its own account; the automation service account does it instead.
    automation = OperationContext(
        ctx.engine, ctx.config, Actor("automation", ActorKind.SERVICE), role=ApiRole.ADMIN
    )
    act(automation, ActionName.ACCOUNT_DISABLE, name="owner")
    with pytest.raises(UsageError, match="last unlocked active admin"):
        act(ctx, ActionName.ACCOUNT_DISABLE, name="automation")
    assert tokens.authenticate(ctx, service.token) is not None
    # Recovery also supports installations whose administrators are already unavailable.
    with acting_as(SYSTEM_ACTOR), ctx.engine.begin() as conn:
        conn.execute(text("UPDATE CFG_ACCOUNTS SET ACTIVE_FLAG='N' WHERE ACCOUNT_ROLE='ADMIN'"))
    monkeypatch.delenv("ETL_CRAFT_TOKEN")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert main(["setup"]) == 2
    assert "--admin-name N --password-stdin" in capsys.readouterr().err
    assert not accounts.has_admin(ctx.engine)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "recovery-owner")
    assert main(["setup"]) == 0
    assert "created admin recovery-owner" in capsys.readouterr().out
    assert accounts.has_admin(ctx.engine)
    assert tokens.authenticate(ctx, service.token) is None
    session = act(ctx, ActionName.LOGIN, name="recovery-owner", password=PASSWORD)
    assert tokens.authenticate(ctx, session.access_token).role == ApiRole.ADMIN
    from fastapi.testclient import TestClient

    from etl_craft.api.app import create_app

    client = TestClient(create_app(ctx))
    assert client.post("/api/v1/setup").status_code == 404


def test_password_reset_and_sign_in_cannot_escape_revocation(project):
    from fixtures.races import two_at_once

    ctx = project
    user(ctx)

    def login():
        try:
            return act(ctx, ActionName.LOGIN, name="alice", password=PASSWORD).access_token
        except UsageError:
            return None

    def reset():
        act(ctx, ActionName.ACCOUNT_RESET_PASSWORD, name="alice", password="new password for alice")

    token, _ = two_at_once(login, reset, at="etl_craft.engine.locks.for_engine")
    assert token is None or tokens.authenticate(ctx, token) is None
    assert (
        act(ctx, ActionName.LOGIN, name="alice", password="new password for alice").metadata.name
        == "alice"
    )


def test_two_recoveries_create_only_one_admin(engine_db):
    from fixtures.races import two_at_once

    ctx = OperationContext(engine_db.engine, engine_db.config, SYSTEM_ACTOR, provisioning=True)

    def recover(name):
        try:
            act(
                ctx,
                ActionName.ACCOUNT_ADD,
                name=name,
                role=ApiRole.ADMIN,
                oidc_subject="sso-" + name,
                recovery=True,
            )
            return True
        except UsageError as error:
            assert "active admin already exists" in str(error)
            return False

    results = two_at_once(
        lambda: recover("one"), lambda: recover("two"), at="etl_craft.engine.locks.for_engine"
    )
    assert sorted(results) == [False, True]


def test_cli_sso_against_the_local_tls_issuer(project, issuer, monkeypatch, capsys):
    from etl_craft.config import resolve_config_path

    ctx = project
    user(ctx, subject="known-subject")
    auth, state = issuer
    path = resolve_config_path()
    raw = yaml.safe_load(path.read_text())
    raw["Auth"] = {"Oidc_issuer": auth.oidc_issuer, "Oidc_client_id": auth.oidc_client_id}
    raw["Artifacts"] = raw.pop("Artifacts")
    path.write_text(yaml.safe_dump(raw, sort_keys=False))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert main(["login"]) == 0
    assert "Signed in as alice" in capsys.readouterr().out
    assert main(["whoami"]) == 0
    assert capsys.readouterr().out == "alice VIEWER\n"
    with ctx.engine.connect() as conn:
        before = conn.execute(
            text("SELECT COUNT(*) AS count FROM AUD_ACTIONS WHERE COMMAND='login'")
        ).scalar_one()
    from etl_craft.services import oidc

    oidc._DISCOVERY.clear()
    state["wrong_issuer"] = True
    assert main(["login"]) == 3
    assert "discovery issuer differs" in capsys.readouterr().err
    with ctx.engine.connect() as conn:
        after = conn.execute(
            text("SELECT COUNT(*) AS count FROM AUD_ACTIONS WHERE COMMAND='login'")
        ).scalar_one()
    assert after == before + 2


def test_user_sessions_and_service_credentials_keep_their_boundaries(project):
    ctx = project
    user(ctx)
    with pytest.raises(UsageError, match="kind=SERVICE"):
        act(ctx, ActionName.TOKEN_CREATE, name="alice", role=ApiRole.VIEWER)
    service = act(ctx, ActionName.TOKEN_CREATE, name="agent", role=ApiRole.OPERATOR)
    with pytest.raises(UsageError, match="sign-in refused"):
        act(ctx, ActionName.LOGIN, name="agent", password=PASSWORD)
    with pytest.raises(UsageError, match="wrong kind"):
        act(ctx, ActionName.ACCOUNT_RESET_PASSWORD, name="agent", password=PASSWORD)
    assert tokens.authenticate(ctx, service.token)
    with pytest.raises(UsageError, match="SERVICE expects a token"):
        accounts.AccountAdd(
            name="bad", kind=AccountKind.SERVICE, role=ApiRole.VIEWER, password=PASSWORD
        )
    with pytest.raises(UsageError, match="USER requires `password`"):
        accounts.AccountAdd(name="bad", role=ApiRole.VIEWER)
    session = act(ctx, ActionName.LOGIN, name="alice", password=PASSWORD)
    with ctx.engine.connect() as conn:
        hashes = (
            conn.execute(text("SELECT TOKEN_SHA256 AS digest FROM CFG_API_TOKENS")).scalars().all()
        )
        recorded = conn.execute(
            text(
                "SELECT REQUESTED_BY AS actor, ARGUMENTS AS arguments FROM AUD_ACTIONS "
                "WHERE COMMAND='login' ORDER BY ACTION_ID"
            )
        ).all()
    assert session.access_token not in hashes
    assert all(len(digest) == 64 for digest in hashes)
    assert recorded[-1].actor == "alice"
    assert PASSWORD not in str(recorded) and session.access_token not in str(recorded)


def test_cli_token_administration_cannot_escalate_a_viewer(project, monkeypatch, capsys):
    ctx = project
    viewer = act(ctx, ActionName.TOKEN_CREATE, name="reader", role=ApiRole.VIEWER)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", viewer.token)
    assert main(["token", "create", "--name", "elevated", "--role", "ADMIN"]) == 26
    assert "ADMIN role is required" in capsys.readouterr().err
    assert not any(a.name == "elevated" for a in act(ctx, ActionName.ACCOUNT_LIST).accounts)
    assert main(["token", "list"]) == 26
    assert "ADMIN role is required" in capsys.readouterr().err


def test_a_refused_password_costs_one_check_whether_or_not_the_account_exists(project, monkeypatch):
    ctx = project
    user(ctx, "sso-only", subject="external-id")
    act(ctx, ActionName.TOKEN_CREATE, name="robot", role=ApiRole.VIEWER)
    checks = []
    real = sessions.verify_password
    monkeypatch.setattr(
        sessions,
        "verify_password",
        lambda password, encoded: checks.append(encoded) or real(password, encoded),
    )
    for name in ("nobody", "robot", "sso-only", "owner"):
        with pytest.raises(UsageError, match="sign-in refused"):
            act(ctx, ActionName.LOGIN, name=name, password="not the right password")
    assert len(checks) == 4
    assert checks[:3] == [sessions.DECOY] * 3 and checks[3] != sessions.DECOY


def test_sso_group_session_absolute_age(project, monkeypatch):
    from etl_craft.core.enums import Transport

    ctx = replace(project, transport=Transport.HTTP)
    user(ctx, subject="external-id")
    act(ctx, ActionName.GROUP_ADD, name="team")
    now = datetime(2026, 10, 27, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(sessions, "datetime", Clock)
    monkeypatch.setattr(tokens, "datetime", Clock)
    signed = sessions.sign_in_subject(ctx, IdentityClaims("external-id", ("team",)))
    assert signed.refresh_expires_at == now + timedelta(hours=ctx.config.auth.session_hours)
    now += timedelta(hours=ctx.config.auth.session_hours - 1)
    refreshed = sessions.refresh(ctx, sessions.TokenInput(token=signed.refresh_token))
    assert refreshed.metadata.expires_at <= signed.refresh_expires_at
    now += timedelta(hours=2)
    with pytest.raises(UsageError, match=r"expired.*login"):
        sessions.refresh(ctx, sessions.TokenInput(token=signed.refresh_token))
    local = act(ctx, ActionName.LOGIN, name="owner", password=PASSWORD)
    assert local.refresh_expires_at == now + timedelta(days=ctx.config.auth.refresh_days)


def test_sign_ins_do_not_serialize(project, monkeypatch):
    from fixtures.races import two_at_once

    user(project, name="first")
    user(project, name="second")
    original = sessions.verify_password

    def check(password, encoded):
        if password == PASSWORD:
            with pytest.raises(UsageError, match="sign-in refused"):
                act(project, ActionName.LOGIN, name="missing", password="incorrect")
        return original(password, encoded)

    monkeypatch.setattr(sessions, "verify_password", check)

    def login(name):
        return act(project, ActionName.LOGIN, name=name, password=PASSWORD)

    first, second = two_at_once(
        lambda: login("first"),
        lambda: login("second"),
        at="etl_craft.services.operations.sessions.verify_password",
    )
    assert tokens.authenticate(project, first.access_token).name == "first"
    assert tokens.authenticate(project, second.access_token).name == "second"
    with pytest.raises(UsageError, match="sign-in refused"):
        act(project, ActionName.LOGIN, name="missing", password=PASSWORD)


def test_cli_lockout_unlock_forced_change_and_personal_settings(project, monkeypatch, capsys):
    ctx = project
    user(ctx)
    monkeypatch.setattr("builtins.input", lambda _: "alice")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda _: "wrong")
    for _ in range(ctx.config.auth.lockout_after):
        assert main(["login"]) == 2
        assert "sign-in refused" in capsys.readouterr().err
    monkeypatch.setattr("getpass.getpass", lambda _: PASSWORD)
    assert main(["login"]) == 2
    assert "Account locked" in capsys.readouterr().err
    admin = act(ctx, ActionName.TOKEN_CREATE, name="automation", role=ApiRole.ADMIN)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", admin.token)
    assert main(["account", "unlock", "--name", "alice"]) == 0
    assert main(["account", "reset-password", "--name", "alice"]) == 0
    monkeypatch.delenv("ETL_CRAFT_TOKEN")
    assert main(["login"]) == 0
    assert "default · CUSTOM · local" in capsys.readouterr().err
    assert main(["whoami", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["environment"] == {"type": "CUSTOM", "name": None}
    assert main(["about", "--json"]) == 26
    assert "temporary password" in capsys.readouterr().err
    answers = iter((PASSWORD, "replacement password", "replacement password"))
    monkeypatch.setattr("getpass.getpass", lambda _: next(answers))
    assert main(["account", "change-password"]) == 0
    capsys.readouterr()
    monkeypatch.setattr("getpass.getpass", lambda _: "replacement password")
    assert main(["login"]) == 0
    capsys.readouterr()
    assert (
        main(["account", "settings", "--theme", "dark", "--timezone", "UTC", "--format", "json"])
        == 0
    )
    assert json.loads(capsys.readouterr().out)["theme"] == "dark"


def test_concurrent_wrong_passwords_serialize_lockout_and_proof_cost(project, monkeypatch):
    from fixtures.races import two_at_once

    ctx = replace(
        project, config=replace(project.config, auth=replace(project.config.auth, lockout_after=2))
    )
    user(ctx)
    calls = []
    original = sessions.verify_password

    def verify(password, stored):
        calls.append(stored)
        return original(password, stored)

    monkeypatch.setattr(sessions, "verify_password", verify)

    def wrong():
        with pytest.raises(UsageError, match="sign-in refused"):
            act(ctx, ActionName.LOGIN, name="alice", password="wrong")

    two_at_once(wrong, wrong, at=(sessions, "verify_password"))
    with ctx.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT FAILED_SIGNINS AS failed, LOCKED_AT AS locked FROM CFG_ACCOUNTS "
                "WHERE ACCOUNT_NAME='alice'"
            )
        ).one()
    assert row.failed == 2 and row.locked is not None
    with pytest.raises(UsageError, match="Account locked"):
        act(ctx, ActionName.LOGIN, name="alice", password=PASSWORD)
    with pytest.raises(UsageError, match="sign-in refused"):
        act(ctx, ActionName.LOGIN, name="missing", password="wrong")
    assert len(calls) == 4 and all(value for value in calls)


def test_successful_signin_audit_commits_with_session_and_supplies_last_signin(
    project, monkeypatch
):
    from etl_craft.engine.audit import ActionRequest

    ctx = project
    user(ctx)
    original = ActionRequest.write

    def unavailable(request, conn):
        if request.command == ActionName.LOGIN and request.outcome == ActionOutcome.SUCCESS:
            raise UsageError("audit unavailable")
        return original(request, conn)

    with monkeypatch.context() as patch:
        patch.setattr(ActionRequest, "write", unavailable)
        with pytest.raises(UsageError, match="audit unavailable"):
            act(ctx, ActionName.LOGIN, name="alice", password=PASSWORD)
    with ctx.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM CFG_API_TOKENS")).scalar_one() == 0
    session = act(ctx, ActionName.LOGIN, name="alice", password=PASSWORD)
    from etl_craft.services.operations.identity import authenticated_context

    who = act(authenticated_context(ctx, session.metadata), ActionName.WHOAMI)
    assert who.last_signin is not None


def test_account_add_accepts_a_piped_password_without_auditing_it(project, monkeypatch, capsys):
    ctx = project
    service = act(ctx, ActionName.TOKEN_CREATE, name="automation", role=ApiRole.ADMIN)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", service.token)
    monkeypatch.setattr(sys, "stdin", io.StringIO(PASSWORD + "\n"))
    assert main(["account", "add", "--name", "piped", "--role", "VIEWER", "--password-stdin"]) == 0
    assert (
        sessions.sign_in(ctx, sessions.SignIn(name="piped", password=PASSWORD)).metadata.name
        == "piped"
    )
    with ctx.engine.connect() as conn:
        evidence = (
            conn.execute(text("SELECT ARGUMENTS AS arguments FROM AUD_ACTIONS")).scalars().all()
        )
    assert PASSWORD not in str(evidence) + str(capsys.readouterr())
    assert (
        main(
            [
                "account",
                "add",
                "--name",
                "bad-pipe",
                "--kind",
                "SERVICE",
                "--role",
                "viewer",
                "--password-stdin",
            ]
        )
        == UsageError.exit_code
    )
    assert "requires a password USER account" in capsys.readouterr().err
    with ctx.engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT COUNT(*) AS n FROM CFG_ACCOUNTS WHERE ACCOUNT_NAME='bad-pipe'")
            ).scalar_one()
            == 0
        )


def test_account_add_without_terminal_names_the_password_stdin_remedy(project, monkeypatch, capsys):
    service = act(project, ActionName.TOKEN_CREATE, name="automation", role=ApiRole.ADMIN)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", service.token)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert (
        main(["account", "add", "--name", "unattended", "--role", "VIEWER"]) == UsageError.exit_code
    )
    assert "pipe a temporary password with --password-stdin" in capsys.readouterr().err
