"""Tests for `hindsight.llm.bedrock.refresh_auth_if_needed`: forced refresh
after a 401/403, and swapping (not mutating) the shared headers dict."""

from __future__ import annotations

import pytest

from hindsight.llm.bedrock import AuthState, refresh_auth_if_needed


class _FakeTokenManager:
    def __init__(self, *, needs_refresh: bool, token: str = "fresh-token"):
        self._needs_refresh = needs_refresh
        self._token = token
        self.get_token_calls = 0

    def needs_refresh(self) -> bool:
        return self._needs_refresh

    def get_token(self) -> str:
        self.get_token_calls += 1
        return self._token


@pytest.fixture
def token_manager(monkeypatch):
    def install(**kwargs) -> _FakeTokenManager:
        tm = _FakeTokenManager(**kwargs)
        monkeypatch.setattr("hindsight.utils.api_key_util.get_token_manager", lambda: tm)
        return tm

    return install


def _state() -> AuthState:
    return AuthState(
        headers={"Content-Type": "application/json", "Authorization": "Bearer old"},
        use_apple_connect_auto_refresh=True,
    )


def test_no_refresh_when_token_manager_says_fresh(token_manager):
    tm = token_manager(needs_refresh=False)
    state = _state()

    refresh_auth_if_needed(state)

    assert tm.get_token_calls == 0
    assert state.headers["Authorization"] == "Bearer old"


def test_force_refreshes_even_when_token_manager_says_fresh(token_manager):
    tm = token_manager(needs_refresh=False)
    state = _state()

    refresh_auth_if_needed(state, force=True)

    assert tm.get_token_calls == 1
    assert state.headers["Authorization"] == "Bearer fresh-token"
    assert state.headers["X-Apple-OIDC-Token"] == "fresh-token"
    assert state.headers["Content-Type"] == "application/json"


def test_refresh_swaps_headers_dict_instead_of_mutating(token_manager):
    """A request that already grabbed `state.headers` must keep a consistent
    snapshot while a refresh runs in another thread."""
    token_manager(needs_refresh=True)
    state = _state()
    snapshot = state.headers

    refresh_auth_if_needed(state)

    assert state.headers is not snapshot
    assert snapshot["Authorization"] == "Bearer old"


def test_force_is_noop_for_static_credentials(token_manager):
    tm = token_manager(needs_refresh=True)
    state = _state()
    state.use_apple_connect_auto_refresh = False

    refresh_auth_if_needed(state, force=True)

    assert tm.get_token_calls == 0
    assert state.headers["Authorization"] == "Bearer old"
