"""Connecting to and locking each Engine DB, against a real database."""

import socket
import threading

import pytest
from sqlalchemy import text

from etl_craft.core.errors import ConfigurationError, LockTimeoutError
from etl_craft.dialects.engine import build_engine
from fixtures.cancellation import wait_for
from fixtures.engine_db import SECRET_VAR


def test_the_engine_url_names_the_database_but_never_the_secret(engine_db):
    url = engine_db.engine.url
    assert url.password is None
    assert "password" not in url.render_as_string(hide_password=False)
    with engine_db.engine.connect() as conn:
        assert conn.execute(text("SELECT 1 AS one")).scalar_one() == 1


def test_a_lock_excludes_other_holders_and_times_out(engine_db):
    dialect, engine = engine_db.dialect, engine_db.engine
    holding, release = threading.Event(), threading.Event()

    def hold():
        with dialect.lock(engine, 42, "migrate"):
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(10)
    try:
        with (
            pytest.raises(LockTimeoutError, match="waiting for migrate"),
            dialect.lock(engine, 42, "migrate", wait_seconds=0.3),
        ):
            pass  # pragma: no cover - the lock is never acquired
        # A different lock is independent.
        with dialect.lock(engine, 43, "other", wait_seconds=1):
            pass
    finally:
        release.set()
        holder.join()
    with dialect.lock(engine, 42, "migrate", wait_seconds=5):
        pass


def test_a_lock_is_released_when_its_holder_raises(engine_db):
    dialect, engine = engine_db.dialect, engine_db.engine
    with pytest.raises(RuntimeError), dialect.lock(engine, 7, "unit"):
        raise RuntimeError
    with dialect.lock(engine, 7, "unit", wait_seconds=1):
        pass


@pytest.mark.engine_postgres
def test_a_lock_outlasts_the_servers_limit_on_idle_transactions(postgres_database):
    """Some servers, Lakebase among them, end a transaction that waits; a long migration does."""
    dialect, engine = postgres_database.dialect, postgres_database.engine
    with engine.begin() as conn:
        name = conn.execute(text("SELECT current_database() AS name")).scalar_one()
        conn.execute(
            text(f"ALTER DATABASE \"{name}\" SET idle_in_transaction_session_timeout = '200ms'")
        )
    engine.dispose()  # Only new connections take the limit.
    with dialect.lock(engine, 42, "migrate"):
        # Once the server has ended a transaction younger than the lock's, the lock's was due too.
        idle = engine.connect()
        pid = idle.execute(text("SELECT pg_backend_pid() AS pid")).scalar_one()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as watcher:
            running = text("SELECT COUNT(*) AS running FROM pg_stat_activity WHERE pid = :pid")
            wait_for(lambda: watcher.execute(running, {"pid": pid}).scalar_one() == 0)
        idle.invalidate()
        with (
            pytest.raises(LockTimeoutError, match="waiting for migrate"),
            dialect.lock(engine, 42, "migrate", wait_seconds=0.2),
        ):
            pass  # pragma: no cover - the lock is still held
    with dialect.lock(engine, 42, "migrate", wait_seconds=5):
        pass


@pytest.mark.engine_postgres
def test_a_connection_gives_up_on_a_server_that_vanished(postgres_database):
    """A failover to another address closes nothing: the system alone would wait 15 minutes."""
    with postgres_database.engine.connect() as conn:
        descriptor = conn.connection.driver_connection.fileno()
        with socket.fromfd(descriptor, socket.AF_INET, socket.SOCK_STREAM) as peer:
            assert peer.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT) == 30_000
            assert peer.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE) == 10
            assert peer.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL) == 10


@pytest.mark.engine_postgres
def test_a_wrong_password_fails_when_connecting(postgres_database, monkeypatch):
    monkeypatch.setenv(SECRET_VAR, "not-the-password")
    engine = build_engine(postgres_database.config)
    try:
        with pytest.raises(Exception, match="password authentication failed"):
            engine.connect()
    finally:
        engine.dispose()


@pytest.mark.engine_postgres
def test_a_secret_removed_after_loading_is_a_configuration_error(postgres_database, monkeypatch):
    monkeypatch.delenv(SECRET_VAR)
    with pytest.raises(ConfigurationError, match=f"{SECRET_VAR}.*not set"):
        build_engine(postgres_database.config)
