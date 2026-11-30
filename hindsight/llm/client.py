"""Async LLM client.

One `AsyncLLMClient` per `AnalysisSession`. Owns a single `httpx.AsyncClient`
so connection pooling works across all stages and all concurrent functions.
Exposes one method — `send()` — that handles auth refresh, retries, and
typed-error mapping.

Thread/loop affinity:
  - All public methods are coroutines.
  - The underlying `httpx.AsyncClient` is created lazily on first use so the
    client can be constructed outside an event loop (e.g. by configuration
    code) and only acquires loop-bound resources when the FastAPI handler
    or CLI's `asyncio.run` actually starts using it.
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx

from hindsight.utils.log_util import get_logger

from .bedrock import (
    AuthState,
    LLMClientConfig,
    build_auth_state,
    build_payload,
    check_token_limit,
    estimate_tokens,
    refresh_auth_if_needed,
)
from .errors import LLMFatalError, LLMResponseShapeError, LLMTransientError

logger = get_logger(__name__)

DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_DELAYS = (60, 60, 90)  # seconds; matches legacy DEFAULT_RETRY_DELAYS

# Connection-level failures (stale keep-alive reset, refused connect, pool
# momentarily exhausted) and read timeouts say nothing about gateway load, so
# they retry after a short delay instead of the long rate-limit / server-error
# backoff above. A read timeout is a single stalled request — observed retries
# complete normally while concurrent requests keep succeeding.
TRANSPORT_RETRY_DELAYS = (0.5, 2, 5)  # seconds

# Auth rejections that trigger one forced token refresh + immediate retry for
# AppleConnect auto-refresh sessions.
AUTH_REJECTED_STATUSES = (401, 403)

# Fraction of the base retry delay used as a +/- jitter window, so many
# concurrently-retrying requests don't all wake up and hammer the gateway at
# the exact same instant (thundering herd after a shared rate-limit window).
RETRY_JITTER_FRACTION = 0.2

# httpx connection pool sizing. `N` connections are sized from the session's
# `max_workers` (one concurrent function analysis ~= one in-flight request)
# plus headroom for the handful of tool calls a single iteration can dispatch
# concurrently (`_execute_tools_concurrently` in `iterate.py`). When no
# `max_workers` hint is available (one-shot callers outside a session), fall
# back to a modest fixed pool.
DEFAULT_MAX_CONNECTIONS = 10
CONNECTION_HEADROOM = 4
KEEPALIVE_EXPIRY_SECONDS = 30.0

# Granular timeouts: the read timeout is the only one that needs to be long
# (waiting on the model to finish generating); connect/write/pool failures
# should surface quickly instead of hanging for the same multi-minute budget.
CONNECT_TIMEOUT_SECONDS = 10.0
WRITE_TIMEOUT_SECONDS = 30.0
POOL_TIMEOUT_SECONDS = 10.0

INPUT_TOO_LONG_ERROR = "input is too long"


@dataclass
class LLMResponse:
    """Parsed response from a successful LLM call."""

    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    raw: Optional[Dict[str, Any]] = None


class AsyncLLMClient:
    """Async client for the Bedrock / Apple GenAI gateway.

    Usage::

        client = AsyncLLMClient(config)
        try:
            response = await client.send(system_prompt, messages)
        finally:
            await client.aclose()

    Or as an async context manager::

        async with AsyncLLMClient(config) as client:
            response = await client.send(system_prompt, messages)
    """

    def __init__(
        self,
        config: LLMClientConfig,
        *,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_delays: tuple[int, ...] = DEFAULT_RETRY_DELAYS,
        max_workers: Optional[int] = None,
    ):
        """
        `max_workers` sizes the httpx connection pool: it should be the
        session's configured concurrent-function limit (`AnalysisContext.
        max_workers`), so one worker's LLM call always has a free connection.
        Headroom is added automatically for the few tool calls one iteration
        can fan out concurrently. Leave unset for one-shot callers outside a
        session (directory classifier, file-summary generator) — they fall
        back to a modest fixed pool.
        """
        self.config = config
        self._auth = build_auth_state(config)
        self._max_retries = max_retries
        self._retry_delays = retry_delays
        self._max_connections = (
            max_workers if max_workers and max_workers > 0 else DEFAULT_MAX_CONNECTIONS
        ) + CONNECTION_HEADROOM
        self._http: Optional[httpx.AsyncClient] = None
        self._http_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def __aenter__(self) -> "AsyncLLMClient":
        await self._ensure_http()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Release HTTP connections. Safe to call multiple times."""
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    # ------------------------------------------------------------------
    # Token budgeting
    # ------------------------------------------------------------------

    def estimate_tokens(self, text: str) -> int:
        return estimate_tokens(text)

    def check_token_limit(self, system_prompt: str, user_prompt: str) -> bool:
        return check_token_limit(self.config, system_prompt, user_prompt)

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    async def send(
        self,
        system_prompt: Optional[str],
        messages: List[Dict[str, Any]],
        *,
        enable_system_cache: bool = True,
        cache_ttl: str = "1h",
    ) -> LLMResponse:
        """Send one request and return its parsed response.

        If `system_prompt` is non-empty, it is prepended as the system message
        (cached when `enable_system_cache=True`). The model's response text
        comes back as `LLMResponse.text`; the raw dict is also retained for
        conversation logging.

        Raises:
            LLMFatalError: 400-class errors or token-limit violations.
            LLMTransientError: 429 / 5xx / timeout after retry exhaustion.
            LLMResponseShapeError: 200 OK but no extractable text content.
        """
        full_messages: list[Dict[str, Any]] = []
        if system_prompt:
            full_messages.append({"role": "system", "content": system_prompt})
        full_messages.extend(messages)

        try:
            payload = build_payload(
                self.config,
                full_messages,
                enable_system_cache=enable_system_cache,
                cache_ttl=cache_ttl,
            )
        except ValueError as exc:
            raise LLMFatalError(str(exc)) from exc

        raw = await self._post_with_retries(payload)
        text = self._extract_text(raw)
        usage = raw.get("usage", {}) if isinstance(raw, dict) else {}
        input_tokens = usage.get("input_tokens", 0) or usage.get("prompt_tokens", 0)
        output_tokens = usage.get("output_tokens", 0) or usage.get("completion_tokens", 0)
        return LLMResponse(
            text=text,
            input_tokens=int(input_tokens or 0),
            output_tokens=int(output_tokens or 0),
            raw=raw,
        )

    async def validate_connection(self) -> bool:
        """Quick handshake — sends a 1-token ping and confirms a usable reply."""
        try:
            response = await self.send(
                system_prompt=None,
                messages=[{"role": "user", "content": "Hello, please respond with 'OK' to confirm connection."}],
                enable_system_cache=False,
            )
            return "OK" in response.text.upper()
        except Exception as exc:
            logger.error(f"Connection validation failed: {exc}")
            return False

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _ensure_http(self) -> httpx.AsyncClient:
        """Create the httpx client lazily under a lock.

        Lazy creation lets us build the client at config time (not loop time)
        and still get a single shared connection pool for all sends.
        """
        if self._http is not None:
            return self._http
        async with self._http_lock:
            if self._http is None:
                self._http = httpx.AsyncClient(
                    timeout=httpx.Timeout(
                        connect=CONNECT_TIMEOUT_SECONDS,
                        read=self.config.timeout,
                        write=WRITE_TIMEOUT_SECONDS,
                        pool=POOL_TIMEOUT_SECONDS,
                    ),
                    limits=httpx.Limits(
                        max_connections=self._max_connections,
                        max_keepalive_connections=self._max_connections,
                        keepalive_expiry=KEEPALIVE_EXPIRY_SECONDS,
                    ),
                    verify=self._auth.verify_ssl,
                    trust_env=False,  # CVE-2024-35195: don't read .netrc
                    follow_redirects=False,
                )
                logger.debug(
                    f"Created httpx.AsyncClient for {self.config.api_url} "
                    f"(verify={self._auth.verify_ssl}, trust_env=False, "
                    f"max_connections={self._max_connections})"
                )
        return self._http

    async def _post_with_retries(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """POST with the legacy retry policy: 3 retries on 429/5xx/timeout/network.

        Connection-level failures and read timeouts retry on
        `TRANSPORT_RETRY_DELAYS`; 429 and 5xx keep the long `retry_delays`
        backoff. A 401/403 on
        an AppleConnect auto-refresh session forces one token refresh and
        retries immediately without consuming a retry attempt.
        """
        http = await self._ensure_http()
        last_error: str = "unknown"
        auth_refreshed = False
        attempt = 0

        while attempt <= self._max_retries:
            # Refresh Apple OIDC token if our session uses auto-refresh.
            # AppleConnectTokenManager is sync; run in a thread so we don't
            # block the event loop on any internal I/O it does.
            await asyncio.to_thread(refresh_auth_if_needed, self._auth)

            start = time.monotonic()
            try:
                response = await http.post(
                    self.config.api_url,
                    headers=self._auth.headers,
                    json=payload,
                )
                duration = time.monotonic() - start
                logger.debug(f"LLM request completed in {duration:.2f}s (status={response.status_code})")

                if response.status_code == 200:
                    if attempt > 0:
                        logger.info(f"LLM request succeeded after {attempt} retries")
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise LLMResponseShapeError(
                            f"Non-JSON 200 response: {response.text[:200]}"
                        ) from exc

                error_text = response.text
                logger.error(
                    f"LLM request failed with status {response.status_code}: {error_text[:500]}"
                )

                if response.status_code == 400 and INPUT_TOO_LONG_ERROR in error_text.lower():
                    raise LLMFatalError("input_too_long", status_code=400)

                if (
                    response.status_code in AUTH_REJECTED_STATUSES
                    and self._auth.use_apple_connect_auto_refresh
                    and not auth_refreshed
                ):
                    auth_refreshed = True
                    logger.warning(
                        f"LLM request rejected with {response.status_code}; forcing token refresh and retrying"
                    )
                    await asyncio.to_thread(refresh_auth_if_needed, self._auth, force=True)
                    continue

                if response.status_code in (500, 502, 503, 504):
                    if attempt < self._max_retries:
                        await self._wait_before_retry(
                            attempt,
                            f"server error {response.status_code}",
                            retry_after=self._parse_retry_after(response),
                        )
                        attempt += 1
                        continue
                    raise LLMTransientError(
                        f"server_error: {error_text[:500]}",
                        status_code=response.status_code,
                    )

                if response.status_code == 429:
                    if attempt < self._max_retries:
                        await self._wait_before_retry(
                            attempt, "rate limit (429)", retry_after=self._parse_retry_after(response)
                        )
                        attempt += 1
                        continue
                    raise LLMTransientError("rate_limit_exceeded", status_code=429)

                # Other 4xx — non-retriable.
                raise LLMFatalError(
                    f"api_error: {error_text[:500]}",
                    status_code=response.status_code,
                )

            except (httpx.PoolTimeout, httpx.ConnectTimeout) as exc:
                # Checked before the generic TimeoutException: these are
                # connection-level, not "the model is slow".
                last_error = f"timeout: {exc!r}"
                if attempt < self._max_retries:
                    await self._wait_before_retry(
                        attempt, f"connection timeout: {exc!r}", delays=TRANSPORT_RETRY_DELAYS
                    )
                    attempt += 1
                    continue
                raise LLMTransientError(last_error) from exc
            except httpx.TimeoutException as exc:
                elapsed = time.monotonic() - start
                last_error = f"timeout after {elapsed:.1f}s: {exc!r}"
                if attempt < self._max_retries:
                    await self._wait_before_retry(
                        attempt,
                        f"{type(exc).__name__} after {elapsed:.1f}s",
                        delays=TRANSPORT_RETRY_DELAYS,
                    )
                    attempt += 1
                    continue
                raise LLMTransientError(last_error) from exc
            except httpx.RequestError as exc:
                last_error = f"network: {exc!r}"
                if attempt < self._max_retries:
                    await self._wait_before_retry(
                        attempt, f"network error: {exc!r}", delays=TRANSPORT_RETRY_DELAYS
                    )
                    attempt += 1
                    continue
                raise LLMTransientError(last_error) from exc

        # Defensive: the loop above either returns or raises.
        raise LLMTransientError(f"max_retries_exceeded: {last_error}")

    async def _wait_before_retry(
        self,
        attempt: int,
        reason: str,
        *,
        retry_after: Optional[float] = None,
        delays: Optional[tuple[float, ...]] = None,
    ) -> None:
        """Sleep before the next retry attempt.

        Honors a server-provided `Retry-After` value when present; otherwise
        backs off by `delays[attempt]` (default: this client's `retry_delays`)
        with +/- jitter so many requests retrying after the same rate-limit
        window don't all wake up and retry at the exact same instant.
        """
        delay = retry_after if retry_after is not None else self._jittered_delay(attempt, delays)
        logger.warning(
            f"LLM request failing ({reason}); waiting {delay:.1f}s before retry "
            f"(attempt {attempt + 1}/{self._max_retries + 1})"
        )
        await asyncio.sleep(delay)

    def _jittered_delay(self, attempt: int, delays: Optional[tuple[float, ...]] = None) -> float:
        schedule = delays or self._retry_delays
        base = schedule[min(attempt, len(schedule) - 1)]
        jitter_span = base * RETRY_JITTER_FRACTION
        return max(0.0, base + random.uniform(-jitter_span, jitter_span))

    @staticmethod
    def _parse_retry_after(response: httpx.Response) -> Optional[float]:
        """Parse a numeric-seconds `Retry-After` header, if present.

        Only the delay-seconds form is supported (what every gateway we talk
        to sends); an HTTP-date value is ignored and falls back to the
        jittered backoff.
        """
        value = response.headers.get("Retry-After")
        if value is None:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            return None

    @staticmethod
    def _extract_text(response: Dict[str, Any]) -> str:
        """Extract the assistant text from either Bedrock or Anthropic shapes.

        Bedrock:   {"choices": [{"message": {"content": "..."}}], "usage": {...}}
        Anthropic: {"content": [{"type": "text", "text": "..."}], "usage": {...}}
        """
        if not isinstance(response, dict):
            raise LLMResponseShapeError(f"Unexpected response type: {type(response).__name__}")

        choices = response.get("choices")
        if isinstance(choices, list) and choices:
            message = choices[0].get("message", {})
            content = message.get("content", "")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
                return "\n".join(parts)

        content_blocks = response.get("content")
        if isinstance(content_blocks, list):
            parts = [b.get("text", "") for b in content_blocks if isinstance(b, dict) and b.get("type") == "text"]
            if parts:
                return "\n".join(parts)

        raise LLMResponseShapeError(f"No extractable text in response (keys: {list(response.keys())})")
