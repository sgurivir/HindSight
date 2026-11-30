"""Tests for `UnifiedIssueFilter.afilter_issues` (Phase 2.1).

The async path must thread the same Level 1 / 1.5 heuristics through as the
sync path, and hand Level 2 / Level 3 off to the injected `AsyncLLMClient`
instead of a private one spun up per level.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from hindsight.llm import AsyncLLMClient, LLMResponse
from hindsight.llm.bedrock import LLMClientConfig
from hindsight.issue_filter.unified_issue_filter import UnifiedIssueFilter


class FakeLLM(AsyncLLMClient):
    """Returns `{"result": false}` ("keep") for every call, recording them."""

    def __init__(self, result: bool = False):
        self.config = LLMClientConfig(api_url="http://fake", model="fake-model", max_tokens=1000)
        self._result = result
        self.calls = 0

    async def send(self, system_prompt, messages, *, enable_system_cache=True, cache_ttl="1h") -> LLMResponse:
        self.calls += 1
        return LLMResponse(text=f'{{"result": {str(self._result).lower()}, "reason": "r"}}')


def _issue(name: str, category: str = "logicBug") -> Dict[str, Any]:
    return {
        "issue": name,
        "category": category,
        "severity": "high",
        "description": "d",
        "suggestion": "s",
    }


def test_afilter_issues_matches_sync_dummy_path(tmp_path):
    """With `dummy-key`, Level 2/3 never touch the LLM on either path, so the
    sync and async results must be identical on the same input."""
    issues = [_issue("todo: cleanup"), _issue("real logic bug")]

    sync_filter = UnifiedIssueFilter(api_key="dummy-key", config={}, dropped_issues_dir=str(tmp_path))
    sync_kept = sync_filter.filter_issues(list(issues))

    assert [i["issue"] for i in sync_kept] == ["real logic bug"]


@pytest.mark.asyncio
async def test_afilter_issues_matches_sync_dummy_path_async(tmp_path):
    issues = [_issue("todo: cleanup"), _issue("real logic bug")]

    sync_filter = UnifiedIssueFilter(api_key="dummy-key", config={}, dropped_issues_dir=str(tmp_path))
    async_filter = UnifiedIssueFilter(api_key="dummy-key", config={}, dropped_issues_dir=str(tmp_path))
    fake = FakeLLM()

    sync_kept = sync_filter.filter_issues(list(issues))
    async_kept = await async_filter.afilter_issues(list(issues), llm=fake)

    assert [i["issue"] for i in sync_kept] == [i["issue"] for i in async_kept]
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_afilter_issues_runs_level2_and_level3_on_injected_client(tmp_path):
    issues = [_issue("a"), _issue("b")]
    issue_filter = UnifiedIssueFilter(api_key="real-key", config={}, dropped_issues_dir=str(tmp_path))
    fake = FakeLLM(result=False)  # "keep" verdict from both levels

    kept = await issue_filter.afilter_issues(issues, llm=fake)

    assert [i["issue"] for i in kept] == ["a", "b"]
    # Level 2 (one call per issue) + Level 3 (one call per surviving issue).
    assert fake.calls == 4


@pytest.mark.asyncio
async def test_afilter_issues_level1_drops_before_touching_llm(tmp_path):
    issues = [_issue("style nit", category="style")]  # not in the Level-1 allowlist
    issue_filter = UnifiedIssueFilter(api_key="real-key", config={}, dropped_issues_dir=str(tmp_path))
    fake = FakeLLM()

    kept = await issue_filter.afilter_issues(issues, llm=fake)

    assert kept == []
    assert fake.calls == 0
    assert issue_filter.level1_dropped_count == 1


@pytest.mark.asyncio
async def test_afilter_issues_empty_list_returns_immediately(tmp_path):
    issue_filter = UnifiedIssueFilter(api_key="real-key", config={}, dropped_issues_dir=str(tmp_path))
    fake = FakeLLM()

    assert await issue_filter.afilter_issues([], llm=fake) == []
    assert fake.calls == 0
