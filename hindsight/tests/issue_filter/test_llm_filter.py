"""Tests for `LLMBasedFilter.afilter_issues` (Level 2 async filtering).

Uses a fake `AsyncLLMClient` so the per-issue verdict calls run on the
injected client, matching the production shape where `afilter_issues` runs
on the session's shared pooled client instead of spinning up its own via
`SyncStageRunner`.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest

from hindsight.llm import AsyncLLMClient, LLMResponse
from hindsight.llm.bedrock import LLMClientConfig
from hindsight.issue_filter.llm_filter import LLMBasedFilter


class FakeLLM(AsyncLLMClient):
    """Returns one scripted verdict per call, tracking concurrency in flight."""

    def __init__(self, verdicts: List[Optional[str]], *, delay: float = 0.0):
        self.config = LLMClientConfig(api_url="http://fake", model="fake-model", max_tokens=1000)
        self._verdicts = list(verdicts)
        self._delay = delay
        self.calls = 0
        self.in_flight = 0
        self.max_in_flight = 0

    async def send(self, system_prompt, messages, *, enable_system_cache=True, cache_ttl="1h") -> LLMResponse:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self._delay:
                await asyncio.sleep(self._delay)
            idx = self.calls
            self.calls += 1
            text = self._verdicts[idx] if idx < len(self._verdicts) else '{"result": false}'
            return LLMResponse(text=text, input_tokens=1, output_tokens=1)
        finally:
            self.in_flight -= 1


def _issue(name: str) -> Dict[str, Any]:
    return {"issue": name, "category": "logicBug", "severity": "high", "description": "d", "suggestion": "s"}


@pytest.mark.asyncio
async def test_afilter_issues_uses_injected_client():
    fake = FakeLLM(verdicts=['{"result": false}', '{"result": true}'])
    issue_filter = LLMBasedFilter(api_key="real-key", config={})

    kept = await issue_filter.afilter_issues([_issue("a"), _issue("b")], llm=fake)

    assert [i["issue"] for i in kept] == ["a"]
    assert fake.calls == 2


@pytest.mark.asyncio
async def test_afilter_issues_parse_failure_keeps_issue():
    fake = FakeLLM(verdicts=["not json at all"])
    issue_filter = LLMBasedFilter(api_key="real-key", config={})

    kept = await issue_filter.afilter_issues([_issue("a")], llm=fake)

    assert [i["issue"] for i in kept] == ["a"]


@pytest.mark.asyncio
async def test_afilter_issues_bounds_concurrency():
    issues = [_issue(str(i)) for i in range(6)]
    fake = FakeLLM(verdicts=['{"result": false}'] * len(issues), delay=0.02)
    issue_filter = LLMBasedFilter(api_key="real-key", config={})

    kept = await issue_filter.afilter_issues(issues, llm=fake, max_concurrency=2)

    assert len(kept) == len(issues)
    assert fake.max_in_flight <= 2


@pytest.mark.asyncio
async def test_afilter_issues_empty_list_returns_immediately():
    fake = FakeLLM(verdicts=[])
    issue_filter = LLMBasedFilter(api_key="real-key", config={})

    assert await issue_filter.afilter_issues([], llm=fake) == []
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_afilter_issues_not_available_returns_all_issues():
    fake = FakeLLM(verdicts=[])
    issue_filter = LLMBasedFilter(api_key="", config={})

    issues = [_issue("a")]
    assert await issue_filter.afilter_issues(issues, llm=fake) == issues
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_afilter_issues_matches_dummy_sync_path():
    """`dummy-key` short-circuits to the same keyword heuristic as the sync path."""
    fake = FakeLLM(verdicts=[])
    issue_filter = LLMBasedFilter(api_key="dummy-key", config={})

    issues = [_issue("todo: fix this later"), _issue("real bug")]
    sync_kept = issue_filter.filter_issues(list(issues))
    async_kept = await issue_filter.afilter_issues(list(issues), llm=fake)

    assert [i["issue"] for i in sync_kept] == [i["issue"] for i in async_kept]
    assert fake.calls == 0
