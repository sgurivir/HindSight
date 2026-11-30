"""Tests for `hindsight.llm.client.AsyncLLMClient` — Phase 1.5 of
`docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`: httpx connection pool sizing,
granular timeouts, retry jitter, and honoring `Retry-After`.

Uses `httpx.MockTransport` so these tests make no real network calls.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from hindsight.llm.bedrock import LLMClientConfig
from hindsight.llm.client import (
    CONNECT_TIMEOUT_SECONDS,
    CONNECTION_HEADROOM,
    DEFAULT_MAX_CONNECTIONS,
    DEFAULT_RETRY_DELAYS,
    POOL_TIMEOUT_SECONDS,
    RETRY_JITTER_FRACTION,
    TRANSPORT_RETRY_DELAYS,
    WRITE_TIMEOUT_SECONDS,
    AsyncLLMClient,
)
from hindsight.llm.errors import LLMFatalError, LLMResponseShapeError, LLMTransientError

_MODEL = "claude-sonnet-4-5"


def _config(**overrides) -> LLMClientConfig:
    kwargs = dict(api_url="http://fake", model=_MODEL, max_tokens=1000, timeout=120.0)
    kwargs.update(overrides)
    return LLMClientConfig(**kwargs)


@pytest.fixture
def captured_kwargs(monkeypatch):
    """Capture the kwargs every `httpx.AsyncClient()` is constructed with."""
    captured: dict = {}
    original_init = httpx.AsyncClient.__init__

    def capturing_init(self, *args, **kwargs):
        captured.update(kwargs)
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", capturing_init)
    return captured


def _install_mock_transport(monkeypatch, handler):
    """Pin every constructed `httpx.AsyncClient` to a `MockTransport`."""
    original_init = httpx.AsyncClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(handler))
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)


# ----------------------------------------------------------------------
# Connection pool sizing (httpx.Limits)
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_limits_sized_from_max_workers(captured_kwargs):
    client = AsyncLLMClient(_config(), max_workers=6)
    try:
        await client._ensure_http()
    finally:
        await client.aclose()

    limits = captured_kwargs["limits"]
    assert isinstance(limits, httpx.Limits)
    assert limits.max_connections == 6 + CONNECTION_HEADROOM
    assert limits.max_keepalive_connections == 6 + CONNECTION_HEADROOM


@pytest.mark.asyncio
async def test_limits_fall_back_to_default_without_max_workers(captured_kwargs):
    client = AsyncLLMClient(_config())
    try:
        await client._ensure_http()
    finally:
        await client.aclose()

    limits = captured_kwargs["limits"]
    assert limits.max_connections == DEFAULT_MAX_CONNECTIONS + CONNECTION_HEADROOM


@pytest.mark.asyncio
async def test_limits_ignore_non_positive_max_workers(captured_kwargs):
    """A zero or negative `max_workers` (misconfiguration) falls back to the
    default pool size rather than producing a useless or negative limit."""
    client = AsyncLLMClient(_config(), max_workers=0)
    try:
        await client._ensure_http()
    finally:
        await client.aclose()

    limits = captured_kwargs["limits"]
    assert limits.max_connections == DEFAULT_MAX_CONNECTIONS + CONNECTION_HEADROOM


@pytest.mark.asyncio
async def test_open_security_llm_sizes_pool_from_max_workers(captured_kwargs):
    """Data-flow's client must follow `--workers`, not the fixed default pool."""
    from hindsight.orchestration.pipeline_security import open_security_llm

    config = {"api_end_point": "http://fake", "model": _MODEL}
    async with open_security_llm(api_key="dummy", config=config, max_workers=20):
        pass

    assert captured_kwargs["limits"].max_connections == 20 + CONNECTION_HEADROOM


# ----------------------------------------------------------------------
# Granular timeouts (httpx.Timeout)
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_timeout_is_granular_per_phase(captured_kwargs):
    client = AsyncLLMClient(_config(timeout=180.0))
    try:
        await client._ensure_http()
    finally:
        await client.aclose()

    timeout = captured_kwargs["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.connect == CONNECT_TIMEOUT_SECONDS
    assert timeout.read == 180.0
    assert timeout.write == WRITE_TIMEOUT_SECONDS
    assert timeout.pool == POOL_TIMEOUT_SECONDS


# ----------------------------------------------------------------------
# Retry delay jitter
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retry_delay_has_jitter_within_bounds():
    """Seeded RNG: jitter is bounded to +/- RETRY_JITTER_FRACTION of the base
    delay, not the raw fixed `DEFAULT_RETRY_DELAYS` value."""
    import random as random_module

    random_module.seed(1234)

    client = AsyncLLMClient(_config())
    base = DEFAULT_RETRY_DELAYS[0]
    delay = client._jittered_delay(0)

    lower = base * (1 - RETRY_JITTER_FRACTION)
    upper = base * (1 + RETRY_JITTER_FRACTION)
    assert lower <= delay <= upper


@pytest.mark.asyncio
async def test_retry_delay_jitter_is_not_always_the_exact_base_value():
    """Over many draws, jitter actually varies the delay (guards against a
    no-op jitter implementation that always returns the base value)."""
    client = AsyncLLMClient(_config())
    base = DEFAULT_RETRY_DELAYS[0]
    delays = {client._jittered_delay(0) for _ in range(20)}
    assert len(delays) > 1
    assert any(d != base for d in delays)


@pytest.mark.asyncio
async def test_server_error_retry_uses_jittered_delay_when_no_retry_after(monkeypatch):
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(503, text="server busy")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {}})

    _install_mock_transport(monkeypatch, handler)

    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    monkeypatch.setattr("hindsight.llm.client.random.uniform", lambda a, b: a)

    client = AsyncLLMClient(_config())
    response = await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()

    assert response.text == "ok"
    assert len(sleeps) == 1
    base = DEFAULT_RETRY_DELAYS[0]
    # random.uniform patched to always return the lower bound (`a`), i.e.
    # `-jitter_span`, so the delay is deterministically `base * (1 - FRACTION)`.
    assert sleeps[0] == pytest.approx(base * (1 - RETRY_JITTER_FRACTION))


# ----------------------------------------------------------------------
# Retry-After header
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retry_after_header_is_honored_on_429(monkeypatch):
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "7"}, text="rate limited")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {}})

    _install_mock_transport(monkeypatch, handler)

    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    client = AsyncLLMClient(_config())
    response = await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()

    assert response.text == "ok"
    assert sleeps == [7.0]


@pytest.mark.asyncio
async def test_retry_after_header_is_honored_on_5xx(monkeypatch):
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(503, headers={"Retry-After": "2.5"}, text="busy")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {}})

    _install_mock_transport(monkeypatch, handler)

    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    client = AsyncLLMClient(_config())
    response = await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()

    assert response.text == "ok"
    assert sleeps == [2.5]


@pytest.mark.asyncio
async def test_non_numeric_retry_after_falls_back_to_jitter(monkeypatch):
    """An HTTP-date `Retry-After` (unsupported) must not crash — fall back to
    the normal jittered backoff instead."""
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(
                429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, text="rate limited"
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {}})

    _install_mock_transport(monkeypatch, handler)

    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    client = AsyncLLMClient(_config())
    response = await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()

    assert response.text == "ok"
    assert len(sleeps) == 1
    base = DEFAULT_RETRY_DELAYS[0]
    assert base * (1 - RETRY_JITTER_FRACTION) <= sleeps[0] <= base * (1 + RETRY_JITTER_FRACTION)


@pytest.mark.asyncio
async def test_final_retry_exhaustion_still_raises_transient_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "0.01"}, text="rate limited")

    _install_mock_transport(monkeypatch, handler)

    async def fake_sleep(delay):
        return None

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    client = AsyncLLMClient(_config(), max_retries=1)
    with pytest.raises(LLMTransientError):
        await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()


# ----------------------------------------------------------------------
# Connection-level failures retry on the short transport schedule
# ----------------------------------------------------------------------

_OK_BODY = {"choices": [{"message": {"content": "ok"}}], "usage": {}}


def _record_sleeps(monkeypatch) -> list[float]:
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return sleeps


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc_type",
    [httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError, httpx.PoolTimeout, httpx.ConnectTimeout],
)
async def test_transport_errors_retry_on_short_delay(monkeypatch, exc_type):
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise exc_type("connection dropped", request=request)
        return httpx.Response(200, json=_OK_BODY)

    _install_mock_transport(monkeypatch, handler)
    sleeps = _record_sleeps(monkeypatch)

    client = AsyncLLMClient(_config())
    response = await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()

    assert response.text == "ok"
    assert len(sleeps) == 1
    assert sleeps[0] <= TRANSPORT_RETRY_DELAYS[0] * (1 + RETRY_JITTER_FRACTION)


@pytest.mark.asyncio
async def test_read_timeout_retries_on_short_delay(monkeypatch):
    """A read timeout is one stalled request, not gateway load — retry quickly."""
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json=_OK_BODY)

    _install_mock_transport(monkeypatch, handler)
    sleeps = _record_sleeps(monkeypatch)

    client = AsyncLLMClient(_config())
    response = await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()

    assert response.text == "ok"
    assert len(sleeps) == 1
    assert sleeps[0] <= TRANSPORT_RETRY_DELAYS[0] * (1 + RETRY_JITTER_FRACTION)


@pytest.mark.asyncio
async def test_transport_error_exhaustion_raises_transient_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("reset", request=request)

    _install_mock_transport(monkeypatch, handler)
    sleeps = _record_sleeps(monkeypatch)

    client = AsyncLLMClient(_config())
    with pytest.raises(LLMTransientError):
        await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()

    assert len(sleeps) == len(TRANSPORT_RETRY_DELAYS)
    assert all(s <= max(TRANSPORT_RETRY_DELAYS) * (1 + RETRY_JITTER_FRACTION) for s in sleeps)


# ----------------------------------------------------------------------
# 401/403: one forced token refresh for auto-refresh sessions
# ----------------------------------------------------------------------


def _install_fake_refresh(monkeypatch, new_token: str = "fresh") -> list[bool]:
    """Replace the client's `refresh_auth_if_needed`; record each `force` value."""
    calls: list[bool] = []

    def fake_refresh(state, *, force: bool = False):
        calls.append(force)
        if force:
            state.headers = {**state.headers, "Authorization": f"Bearer {new_token}"}

    monkeypatch.setattr("hindsight.llm.client.refresh_auth_if_needed", fake_refresh)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_auth_rejection_forces_refresh_and_retries(monkeypatch, status):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") == "Bearer fresh":
            return httpx.Response(200, json=_OK_BODY)
        return httpx.Response(status, text="token expired")

    _install_mock_transport(monkeypatch, handler)
    sleeps = _record_sleeps(monkeypatch)
    calls = _install_fake_refresh(monkeypatch)

    client = AsyncLLMClient(_config(), max_retries=0)
    client._auth.use_apple_connect_auto_refresh = True
    response = await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()

    assert response.text == "ok"
    assert calls.count(True) == 1
    # Immediate retry, and it doesn't consume a retry attempt (max_retries=0).
    assert sleeps == []


@pytest.mark.asyncio
async def test_auth_rejection_after_refresh_is_fatal(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="still rejected")

    _install_mock_transport(monkeypatch, handler)
    _record_sleeps(monkeypatch)
    calls = _install_fake_refresh(monkeypatch)

    client = AsyncLLMClient(_config())
    client._auth.use_apple_connect_auto_refresh = True
    with pytest.raises(LLMFatalError):
        await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()

    assert calls.count(True) == 1


@pytest.mark.asyncio
async def test_auth_rejection_without_auto_refresh_is_fatal(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="bad key")

    _install_mock_transport(monkeypatch, handler)
    calls = _install_fake_refresh(monkeypatch)

    client = AsyncLLMClient(_config())
    with pytest.raises(LLMFatalError):
        await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()

    assert True not in calls


# ----------------------------------------------------------------------
# Malformed 200 body
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_non_json_200_raises_response_shape_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>gateway error page</html>")

    _install_mock_transport(monkeypatch, handler)

    client = AsyncLLMClient(_config())
    with pytest.raises(LLMResponseShapeError):
        await client.send(system_prompt=None, messages=[{"role": "user", "content": "hi"}])
    await client.aclose()
