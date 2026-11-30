"""Tests for `FileNameExtractorFromTrace.aextract_file_names` (Phase 2.2).

Covers the async counterpart of `extract_file_names`: parses fenced and bare
JSON arrays the same way the sync path does, and returns `[]` (with a logged
warning, not an exception) on an empty or invalid response.
"""

from __future__ import annotations

import pytest

from hindsight.llm import AsyncLLMClient, LLMResponse
from hindsight.llm.bedrock import LLMClientConfig
from hindsight.core.trace_util.file_name_extractor_from_trace import FileNameExtractorFromTrace


class FakeLLM(AsyncLLMClient):
    def __init__(self, text: str):
        self.config = LLMClientConfig(api_url="http://fake", model="fake-model", max_tokens=1000)
        self._text = text
        self.calls = 0

    async def send(self, system_prompt, messages, *, enable_system_cache=True, cache_ttl="1h") -> LLMResponse:
        self.calls += 1
        return LLMResponse(text=self._text)


def _extractor() -> FileNameExtractorFromTrace:
    return FileNameExtractorFromTrace(config={"api_key": "dummy-key"})


@pytest.mark.asyncio
async def test_aextract_file_names_parses_bare_json_array():
    extractor = _extractor()
    fake = FakeLLM('["Foo.swift", "Bar.swift"]')

    names = await extractor.aextract_file_names("trace content", llm=fake)

    assert names == ["Foo.swift", "Bar.swift"]
    assert fake.calls == 1


@pytest.mark.asyncio
async def test_aextract_file_names_parses_fenced_json_array():
    extractor = _extractor()
    fake = FakeLLM('```json\n["Foo.swift"]\n```')

    names = await extractor.aextract_file_names("trace content", llm=fake)

    assert names == ["Foo.swift"]


@pytest.mark.asyncio
async def test_aextract_file_names_invalid_json_returns_empty_and_warns(caplog):
    extractor = _extractor()
    fake = FakeLLM("not json at all")

    with caplog.at_level("ERROR"):
        names = await extractor.aextract_file_names("trace content", llm=fake)

    assert names == []
    assert any("Failed to parse" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_aextract_file_names_empty_response_returns_empty():
    extractor = _extractor()
    fake = FakeLLM("")

    names = await extractor.aextract_file_names("trace content", llm=fake)

    assert names == []


@pytest.mark.asyncio
async def test_aextract_file_names_filters_non_string_items():
    extractor = _extractor()
    fake = FakeLLM('["Foo.swift", 42, "", "Bar.swift"]')

    names = await extractor.aextract_file_names("trace content", llm=fake)

    assert names == ["Foo.swift", "Bar.swift"]


@pytest.mark.asyncio
async def test_aextract_file_names_matches_sync_extraction_on_same_input(monkeypatch):
    """`aextract_file_names` and `extract_file_names` must agree on parsing."""
    extractor = _extractor()
    fake = FakeLLM('["A.swift", "B.swift"]')

    async_names = await extractor.aextract_file_names("trace content", llm=fake)

    monkeypatch.setattr(
        "hindsight.core.trace_util.file_name_extractor_from_trace.one_shot_text_sync",
        lambda *a, **k: '["A.swift", "B.swift"]',
    )
    sync_names = extractor.extract_file_names("trace content")

    assert async_names == sync_names == ["A.swift", "B.swift"]
