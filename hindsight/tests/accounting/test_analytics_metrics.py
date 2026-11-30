"""Tests for `AnalyticsMetrics` — the single `_connect()` context-manager
helper that replaced seven duplicated `try/finally: conn.close()` blocks,
and the session/token/function-analysis CRUD behavior it backs.
"""

from __future__ import annotations

import inspect
import sqlite3

import pytest

from hindsight.accounting.analytics_metrics import AnalyticsMetrics


@pytest.fixture
def metrics(tmp_path):
    return AnalyticsMetrics(str(tmp_path / "analytics.db"))


def test_only_one_sqlite3_connect_call_site_in_source():
    """Guards against regressing back to seven ad-hoc connect/close blocks."""
    source = inspect.getsource(AnalyticsMetrics)
    assert source.count("sqlite3.connect(") == 1


def test_connect_closes_connection_on_success(metrics):
    with metrics._connect() as conn:
        conn.execute("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_connect_closes_connection_on_exception(metrics):
    conn_holder = {}
    with pytest.raises(ValueError):
        with metrics._connect() as conn:
            conn_holder["conn"] = conn
            raise ValueError("boom")
    with pytest.raises(sqlite3.ProgrammingError):
        conn_holder["conn"].execute("SELECT 1")


def test_connect_row_factory_enabled(metrics):
    with metrics._connect(row_factory=True) as conn:
        assert conn.row_factory is sqlite3.Row


def test_connect_row_factory_disabled_by_default(metrics):
    with metrics._connect() as conn:
        assert conn.row_factory is None


def test_create_session_round_trip(metrics):
    session_id = metrics.create_session("alice", "my-repo", "/repos/my-repo", "tok-123")
    info = metrics.get_session_info(session_id)
    assert info is not None
    assert info.user_name == "alice"
    assert info.repo == "my-repo"
    assert info.repo_dir == "/repos/my-repo"
    assert info.auth_token == "tok-123"


def test_get_session_info_missing_returns_none(metrics):
    assert metrics.get_session_info("does-not-exist") is None


def test_add_tokens_used_and_dump_token_usage(metrics):
    session_id = metrics.create_session("alice", "my-repo", "/repos/my-repo", "tok-123")
    metrics.add_tokens_used(session_id, token_count=100, retry_errors=1, cost_usd=0.5)
    metrics.add_tokens_used(session_id, token_count=50, retry_errors=0, cost_usd=0.25)

    summary = metrics.dump_token_usage()
    assert summary["total_tokens"] == 150
    assert summary["total_retries"] == 1
    assert summary["total_cost_usd"] == pytest.approx(0.75)
    assert len(summary["by_user"]) == 1
    assert summary["by_user"][0]["user_name"] == "alice"


def test_add_function_analysis_rejects_invalid_result(metrics):
    session_id = metrics.create_session("alice", "my-repo", "/repos/my-repo", "tok-123")
    with pytest.raises(ValueError):
        metrics.add_function_analysis(session_id, 1, "maybe")


def test_dump_all_sessions_aggregates_tokens_and_functions(metrics):
    session_id = metrics.create_session("alice", "my-repo", "/repos/my-repo", "tok-123")
    metrics.add_tokens_used(session_id, token_count=10, cost_usd=0.1)
    metrics.add_function_analysis(session_id, 2, "pass")

    sessions = metrics.dump_all_sessions()
    assert len(sessions) == 1
    session = sessions[0]
    assert session["session_id"] == session_id
    assert session["total_tokens"] == 10
    assert session["functions_passed"] == 1
    assert session["functions_failed"] == 0
    # Auth token is truncated for security in the dump.
    assert session["auth_token"] == "tok-123..."


def test_load_db_is_idempotent(tmp_path):
    db_path = str(tmp_path / "analytics.db")
    first = AnalyticsMetrics(db_path)
    first.create_session("alice", "my-repo", "/repos/my-repo", "tok")

    # Re-opening the same DB must not fail and must see prior data.
    second = AnalyticsMetrics(db_path)
    sessions = second.dump_all_sessions()
    assert len(sessions) == 1
