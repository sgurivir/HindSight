"""Tests for `FileOrDirectorySummaryGenerator.aget_summary_of_file` (Phase 2.2)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from hindsight.llm import AsyncLLMClient, LLMResponse
from hindsight.llm.bedrock import LLMClientConfig
from hindsight.core.proj_util.file_or_directory_summary_generator import (
    FileOrDirectorySummaryGenerator,
)


class FakeLLM(AsyncLLMClient):
    def __init__(self, text: str):
        self.config = LLMClientConfig(api_url="http://fake", model="fake-model", max_tokens=1000)
        self._text = text
        self.calls = 0

    async def send(self, system_prompt, messages, *, enable_system_cache=True, cache_ttl="1h") -> LLMResponse:
        self.calls += 1
        return LLMResponse(text=self._text)


@pytest.mark.asyncio
async def test_aget_summary_of_file_returns_summary(tmp_path):
    (tmp_path / "foo.py").write_text("def foo():\n    pass\n")
    generator = FileOrDirectorySummaryGenerator("aws_bedrock", {"api_key": "dummy-key"})
    fake = FakeLLM('{"summary": "Defines a no-op function foo()."}')

    with patch.object(FileOrDirectorySummaryGenerator, "_get_or_create_registry", return_value=None):
        summary = await generator.aget_summary_of_file(str(tmp_path), "foo.py", llm=fake)

    assert summary == "Defines a no-op function foo()."
    assert fake.calls == 1


@pytest.mark.asyncio
async def test_aget_summary_of_file_missing_file_returns_error_without_llm_call(tmp_path):
    generator = FileOrDirectorySummaryGenerator("aws_bedrock", {"api_key": "dummy-key"})
    fake = FakeLLM('{"summary": "unused"}')

    summary = await generator.aget_summary_of_file(str(tmp_path), "missing.py", llm=fake)

    assert "not found" in summary.lower()
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_aget_summary_of_file_invalid_verdict_returns_error(tmp_path):
    (tmp_path / "foo.py").write_text("x = 1\n")
    generator = FileOrDirectorySummaryGenerator("aws_bedrock", {"api_key": "dummy-key"})
    fake = FakeLLM("not valid json")

    with patch.object(FileOrDirectorySummaryGenerator, "_get_or_create_registry", return_value=None):
        summary = await generator.aget_summary_of_file(str(tmp_path), "foo.py", llm=fake)

    assert summary.startswith("Error")
