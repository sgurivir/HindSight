"""Tests for the async prior-knowledge wrappers in
`hindsight.orchestration.prior_knowledge` — Phase 1.2 of
`docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`.

`aformat_prior_knowledge_for_function[s]` run the sync recall in
`asyncio.to_thread` so pipelines (all `async def`) never block the event loop
on the knowledge store's sqlite calls.
"""

from __future__ import annotations

import pytest

from hindsight.core.knowledge import KnowledgeStore
from hindsight.orchestration.prior_knowledge import (
    aformat_prior_knowledge_for_function,
    aformat_prior_knowledge_for_functions,
    format_prior_knowledge_for_function,
    format_prior_knowledge_for_functions,
)


@pytest.fixture
def store(tmp_path):
    s = KnowledgeStore(db_path=str(tmp_path / "k.db"), repo_name="demo")
    s.record_learning(
        subject="code",
        kind="summary",
        entity_key="src/foo.swift::myFunc",
        summary="parses JSON safely",
        confidence=0.9,
        file_path="src/foo.swift",
        function_name="myFunc",
    )
    s.record_learning(
        subject="code",
        kind="summary",
        entity_key="src/bar.swift::otherFunc",
        summary="formats a date",
        confidence=0.7,
        file_path="src/bar.swift",
        function_name="otherFunc",
    )
    yield s
    s.close()


@pytest.mark.asyncio
async def test_single_function_matches_sync_version(store):
    sync_result = format_prior_knowledge_for_function(
        store, "code", function_name="myFunc", file_path="src/foo.swift"
    )
    async_result = await aformat_prior_knowledge_for_function(
        store, "code", function_name="myFunc", file_path="src/foo.swift"
    )
    assert async_result == sync_result
    assert async_result is not None
    assert "parses JSON safely" in async_result


@pytest.mark.asyncio
async def test_multi_function_matches_sync_version(store):
    functions = [("myFunc", "src/foo.swift", None), ("otherFunc", "src/bar.swift", None)]
    sync_result = format_prior_knowledge_for_functions(store, "code", functions)
    async_result = await aformat_prior_knowledge_for_functions(store, "code", functions)
    assert async_result == sync_result
    assert "parses JSON safely" in async_result
    assert "formats a date" in async_result


@pytest.mark.asyncio
async def test_single_function_none_store_returns_none():
    result = await aformat_prior_knowledge_for_function(
        None, "code", function_name="myFunc"
    )
    assert result is None


@pytest.mark.asyncio
async def test_multi_function_none_store_returns_none():
    result = await aformat_prior_knowledge_for_functions(
        None, "code", [("myFunc", None, None)]
    )
    assert result is None


@pytest.mark.asyncio
async def test_single_function_store_raising_returns_none_and_does_not_raise(store, monkeypatch, caplog):
    def _boom(*args, **kwargs):
        raise RuntimeError("sqlite exploded")

    monkeypatch.setattr(store, "recall_by_function", _boom)
    with caplog.at_level("WARNING"):
        result = await aformat_prior_knowledge_for_function(
            store, "code", function_name="myFunc"
        )
    assert result is None
    assert any(r.exc_info is not None for r in caplog.records)


@pytest.mark.asyncio
async def test_multi_function_store_raising_returns_none_and_does_not_raise(store, monkeypatch, caplog):
    def _boom(*args, **kwargs):
        raise RuntimeError("sqlite exploded")

    monkeypatch.setattr(store, "recall_by_function", _boom)
    with caplog.at_level("WARNING"):
        result = await aformat_prior_knowledge_for_functions(
            store, "code", [("myFunc", None, None)]
        )
    assert result is None
    assert any(r.exc_info is not None for r in caplog.records)


@pytest.mark.asyncio
async def test_multi_function_no_hits_returns_none(store):
    result = await aformat_prior_knowledge_for_functions(
        store, "code", [("nonexistentFunc", None, None)]
    )
    assert result is None
