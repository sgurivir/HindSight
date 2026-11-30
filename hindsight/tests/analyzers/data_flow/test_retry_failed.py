"""Tests for the shared data-flow retry-after-backoff helper."""

from __future__ import annotations

import logging

import pytest

from hindsight.analyzers.data_flow.retry_failed import retry_failed_analysis

FAILED_REASONS = {"LLM request failed", "Empty LLM response"}


class _FakeAnalyzer:
    """Stand-in for ExternalInputAnalyzer / SinkAnalyzer: tracks `_results` and
    records which functions it was asked to (re)analyze."""

    def __init__(self, retry_outcomes=None):
        self._results = {}
        self._retry_outcomes = retry_outcomes or {}
        self.analyze_all_calls = []

    async def analyze_all(self, functions):
        self.analyze_all_calls.append(list(functions))
        return {f: self._retry_outcomes[f] for f in functions}


@pytest.mark.asyncio
async def test_retries_only_failed_items_and_merges_results():
    original = _FakeAnalyzer()
    original._results = {"ok_fn": (True, "fine", []), "bad_fn": (False, "LLM request failed", [])}
    results = dict(original._results)

    retry_analyzer = _FakeAnalyzer(retry_outcomes={"bad_fn": (True, "fine on retry", [])})
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    await retry_failed_analysis(
        analyzer=original,
        results=results,
        failed_reasons=FAILED_REASONS,
        build_retry_analyzer=lambda: retry_analyzer,
        logger=logging.getLogger("test"),
        label="external-input",
        sleep=fake_sleep,
    )

    # Only the failed function was retried — the already-successful one was left alone.
    assert retry_analyzer.analyze_all_calls == [["bad_fn"]]
    # Results merged: bad_fn now reflects the retry outcome, ok_fn untouched.
    assert results["bad_fn"] == (True, "fine on retry", [])
    assert results["ok_fn"] == (True, "fine", [])
    # The backoff slept exactly once.
    assert sleeps == [60.0]
    # The original analyzer's `_results` picked up the retried value too.
    assert original._results["bad_fn"] == (True, "fine on retry", [])


@pytest.mark.asyncio
async def test_retries_items_with_error_prefixed_reason():
    original = _FakeAnalyzer()
    results = {"bad_fn": (False, "Error: timeout", [])}
    retry_analyzer = _FakeAnalyzer(retry_outcomes={"bad_fn": (True, "fine on retry", [])})

    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    await retry_failed_analysis(
        analyzer=original,
        results=results,
        failed_reasons=FAILED_REASONS,
        build_retry_analyzer=lambda: retry_analyzer,
        logger=logging.getLogger("test"),
        label="sink",
        sleep=fake_sleep,
    )

    assert retry_analyzer.analyze_all_calls == [["bad_fn"]]
    assert results["bad_fn"] == (True, "fine on retry", [])
    assert sleeps == [60.0]


@pytest.mark.asyncio
async def test_no_retry_when_nothing_failed():
    original = _FakeAnalyzer()
    results = {"ok_fn": (True, "fine", [])}
    build_calls = []

    def build_retry_analyzer():
        build_calls.append(1)
        return _FakeAnalyzer()

    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    await retry_failed_analysis(
        analyzer=original,
        results=results,
        failed_reasons=FAILED_REASONS,
        build_retry_analyzer=build_retry_analyzer,
        logger=logging.getLogger("test"),
        label="external-input",
        sleep=fake_sleep,
    )

    # No failures → no backoff sleep, no retry analyzer built.
    assert sleeps == []
    assert build_calls == []
    assert results == {"ok_fn": (True, "fine", [])}
