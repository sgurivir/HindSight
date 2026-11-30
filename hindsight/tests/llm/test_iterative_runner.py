"""Integration tests for IterativeRunner driven by a fake LLM client.

Verifies the runner end-to-end: tool dispatch, concurrent multi-tool turns,
fallback-guidance retry, and max-iterations termination.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

import pytest

from hindsight.llm import (
    AsyncLLMClient,
    IterativeRunner,
    LLMResponse,
    ToolCall,
    stage_4b_analysis,
    stage_da_diff_context,
)
from hindsight.llm.bedrock import LLMClientConfig


class FakeClient(AsyncLLMClient):
    """LLM client stub: returns canned text in order, records every send."""

    def __init__(self, responses: List[str]):
        # Skip the real __init__ — we don't want an httpx client.
        self.config = LLMClientConfig(
            api_url="http://fake", model="claude-sonnet-4-5", max_tokens=64000
        )
        self._responses = list(responses)
        self.sends: list[Dict[str, Any]] = []

    async def send(
        self,
        system_prompt: Optional[str],
        messages: List[Dict[str, Any]],
        *,
        enable_system_cache: bool = True,
        cache_ttl: str = "1h",
    ) -> LLMResponse:
        self.sends.append({"system": system_prompt, "messages": messages})
        if not self._responses:
            raise RuntimeError("FakeClient out of responses")
        text = self._responses.pop(0)
        return LLMResponse(
            text=text,
            input_tokens=10,
            output_tokens=5,
            raw={
                "choices": [{"message": {"content": text}}],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )

    async def aclose(self) -> None:
        pass


class FakeTools:
    def __init__(self, results: Dict[str, str]):
        self.results = results
        self.calls: list[ToolCall] = []

    async def execute(self, call: ToolCall, *, allowed) -> str:
        self.calls.append(call)
        if call.name not in allowed:
            return f"Error: tool '{call.name}' not in allowed set"
        return self.results.get(call.name, "")


@pytest.mark.asyncio
async def test_runner_happy_path():
    responses = [
        '```json\n{"tool": "readFile", "path": "src/foo.py", "reason": "explore"}\n```',
        '[{"file_path": "src/foo.py", "function_name": "foo", "issue": "x", "severity": "high", "category": "memory"}]',
    ]
    client = FakeClient(responses)
    tools = FakeTools({"readFile": "fake content"})
    runner = IterativeRunner(client)

    outcome = await runner.run(
        stage_4b_analysis("sys"),
        user_prompt="Analyze",
        tools=tools,
    )

    assert outcome.error is None
    parsed = outcome.value
    assert parsed == [
        {"file_path": "src/foo.py", "function_name": "foo", "issue": "x", "severity": "high", "category": "memory"}
    ]
    assert outcome.iterations == 2
    assert outcome.input_tokens == 20
    assert outcome.output_tokens == 10
    assert outcome.dropped_items == 0
    assert len(tools.calls) == 1


@pytest.mark.asyncio
async def test_runner_does_not_reparse_the_extracted_value(monkeypatch):
    """`run()` returns the stage extractor's parsed value directly — `iterate.py`
    must not call `json.loads` again on a final answer it already has as a
    parsed object (Phase 1.4 of the remediation plan: the old code re-parsed
    `extract_json`'s string return value, which is now redundant).

    Uses a stage whose `extract_json`/`validate_json` never touch `json.loads`
    themselves, so any call counted here can only come from `iterate.py`.
    """
    from hindsight.llm.stages import StageSpec

    probe_value = {"result": True}
    stage = StageSpec(
        name="reparse_probe",
        system_prompt="sys",
        extract_json=lambda _text: probe_value,
        validate_json=lambda value: value is probe_value,
        fallback_guidance=lambda _reason: "retry",
        supported_tools=frozenset(),
        max_iterations=3,
    )

    import hindsight.llm.iterate as iterate_module

    calls = 0
    real_loads = json.loads

    def _counting_loads(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_loads(*args, **kwargs)

    monkeypatch.setattr(iterate_module.json, "loads", _counting_loads)

    client = FakeClient(["anything, the stage ignores this text"])
    runner = IterativeRunner(client)
    outcome = await runner.run(stage, user_prompt="analyze")

    assert outcome.value is probe_value
    assert calls == 0, "iterate.py must not re-parse a value extract_json already parsed"


@pytest.mark.asyncio
async def test_runner_dispatches_multiple_tools_in_one_turn():
    """The LLM emits 3 tool requests in one response → all 3 are dispatched."""
    responses = [
        '```json\n{"tool": "readFile", "path": "a.py", "reason": "x"}\n```\n'
        '```json\n{"tool": "readFile", "path": "b.py", "reason": "y"}\n```\n'
        '```json\n{"tool": "checkFileSize", "path": "c.py", "reason": "z"}\n```',
        "[]",
    ]
    client = FakeClient(responses)
    tools = FakeTools({"readFile": "content"})
    runner = IterativeRunner(client)

    outcome = await runner.run(
        stage_4b_analysis("sys"),
        user_prompt="analyze",
        tools=tools,
    )

    assert outcome.value == []
    # All 3 calls attempted (checkFileSize will be rejected by allowed-set check).
    assert len(tools.calls) == 3


@pytest.mark.asyncio
async def test_runner_retries_with_pydantic_error_from_output_model():
    """Stage Da (`ContextBundle`) accepts a shape-wrong-but-present dict as a
    candidate (`_extract_diff_context`'s last-resort fallback), so
    `validate_json` rejects it — `describe_output_model_error` should turn
    that into the pydantic `ValidationError` text instead of the generic
    "didn't match the required schema" message, and the LLM should be able
    to recover on the next turn.
    """
    responses = [
        json.dumps({"unexpected_shape": True, "note": "no changed_functions here"}),
        json.dumps({"primary_function": {"name": "parseConfig"}}),
    ]
    client = FakeClient(responses)
    tools = FakeTools({})
    runner = IterativeRunner(client)

    outcome = await runner.run(stage_da_diff_context("sys"), user_prompt="analyze", tools=tools)

    assert outcome.value == {"primary_function": {"name": "parseConfig"}}
    assert outcome.iterations == 2

    second_user_msgs = [m for m in client.sends[1]["messages"] if m["role"] == "user"]
    assert any(
        "must contain 'primary_function' or 'changed_functions'" in m["content"] for m in second_user_msgs
    )


@pytest.mark.asyncio
async def test_runner_exhausts_retries_surfaces_stage_failure():
    """When the LLM never produces a valid bundle, the runner gives up after
    `max_iterations` and surfaces the last raw text rather than raising —
    the stage failure is the caller's to handle, not an exception here."""
    responses = [
        json.dumps({"unexpected_shape": True}),
        json.dumps({"still_wrong": True}),
    ]
    client = FakeClient(responses)
    tools = FakeTools({})
    runner = IterativeRunner(client)

    outcome = await runner.run(
        stage_da_diff_context("sys"),
        user_prompt="analyze",
        tools=tools,
        max_iterations=2,
    )

    assert outcome.error is None
    assert outcome.iterations == 2
    assert outcome.value == json.dumps({"still_wrong": True})


@pytest.mark.asyncio
async def test_runner_falls_back_and_retries_on_invalid_json():
    responses = ["Just prose, no JSON at all.", "[]"]
    client = FakeClient(responses)
    tools = FakeTools({})
    runner = IterativeRunner(client)

    outcome = await runner.run(stage_4b_analysis("sys"), user_prompt="analyze", tools=tools)
    assert outcome.value == []
    assert outcome.iterations == 2
    # The second send must include the fallback guidance somewhere.
    second_user_msgs = [m for m in client.sends[1]["messages"] if m["role"] == "user"]
    assert any("did not contain a valid issues array" in m["content"] for m in second_user_msgs)


@pytest.mark.asyncio
async def test_runner_returns_last_text_on_max_iterations():
    responses = ["nope 1", "nope 2"]
    client = FakeClient(responses)
    tools = FakeTools({})
    runner = IterativeRunner(client)

    outcome = await runner.run(
        stage_4b_analysis("sys"),
        user_prompt="analyze",
        tools=tools,
        max_iterations=2,
    )
    assert outcome.iterations == 2
    assert outcome.value == "nope 2"


@pytest.mark.asyncio
async def test_runner_defers_reads_when_batched_with_lookup_knowledge():
    """Janus-style: when the LLM batches `lookup_knowledge` with a file
    read in the same turn, only the lookup runs. The read is deferred so
    the LLM can decide whether it's still needed after seeing the lookup
    result. This prevents cache hits from being followed by redundant
    reads on the same turn."""
    responses = [
        # Turn 1: LLM batches a lookup and a read.
        '```json\n{"tool": "lookup_knowledge", "query": "foo"}\n```\n'
        '```json\n{"tool": "readFile", "path": "src/foo.py", "reason": "explore"}\n```',
        # Turn 2: after seeing the lookup, LLM decides the read isn't needed.
        "[]",
    ]
    client = FakeClient(responses)
    tools = FakeTools({
        "lookup_knowledge": '[{"summary":"cached"}]',
        "readFile": "SHOULD NOT BE READ",
    })
    runner = IterativeRunner(client)

    outcome = await runner.run(
        stage_4b_analysis("sys"),
        user_prompt="analyze",
        tools=tools,
    )
    assert outcome.value == []
    # Only the lookup ran on turn 1 — the read was deferred.
    executed_names = [c.name for c in tools.calls]
    assert executed_names == ["lookup_knowledge"]
    # Turn 2's messages must include the deferred-reads note.
    second_user_msgs = [m for m in client.sends[1]["messages"] if m["role"] == "user"]
    assert any("deferred" in m["content"].lower() for m in second_user_msgs)


@pytest.mark.asyncio
async def test_runner_does_not_defer_when_no_lookup_present():
    """No `lookup_knowledge` in the turn → no deferral; reads run as usual."""
    responses = [
        '```json\n{"tool": "readFile", "path": "a.py", "reason": "x"}\n```\n'
        '```json\n{"tool": "readFile", "path": "b.py", "reason": "y"}\n```',
        "[]",
    ]
    client = FakeClient(responses)
    tools = FakeTools({"readFile": "content"})
    runner = IterativeRunner(client)

    outcome = await runner.run(
        stage_4b_analysis("sys"),
        user_prompt="analyze",
        tools=tools,
    )
    assert outcome.value == []
    assert [c.name for c in tools.calls] == ["readFile", "readFile"]



@pytest.mark.asyncio
async def test_transcript_records_system_prompt_user_prompt_and_response(tmp_path):
    """The on-disk transcript must capture the full exchange.

    The system prompt is sent out-of-band (not in `messages`), so without
    explicit plumbing a transcript shows the answer but not the schema it was
    answering against — which is what you need when a response is missing a
    required field. The response here has neither `issue` nor `description`,
    so the per-item leniency in `IssueList` drops it from the final value —
    but the raw text must still show up in the transcript.
    """
    from hindsight.llm.logger import ConversationLogger

    system_prompt = "SYSTEM RULES: every issue MUST carry a category field."
    client = FakeClient(['[{"severity": "high"}]'])
    conv_logger = ConversationLogger(str(tmp_path), analyzer="spindump_analysis")
    runner = IterativeRunner(client, conversation_logger=conv_logger)

    outcome = await runner.run(
        stage_4b_analysis(system_prompt),
        user_prompt="USER PROMPT MARKER",
        context_info="spindump_analysis:spindump_abm-helper_0xcb3",
    )
    assert outcome.value == []
    assert outcome.dropped_items == 1

    written = list((tmp_path / "prompts_sent" / "spindump_analysis").glob("*.md"))
    assert len(written) == 1
    transcript = written[0].read_text(encoding="utf-8")

    assert "## SYSTEM PROMPT" in transcript
    assert system_prompt in transcript
    assert "USER PROMPT MARKER" in transcript
    assert "### ASSISTANT RESPONSE" in transcript
    assert '[{"severity": "high"}]' in transcript
    assert "**Token Usage:** Input: 10, Output: 5" in transcript
    assert "spindump_abm-helper_0xcb3" in transcript


@pytest.mark.asyncio
async def test_transcript_records_tool_calls_and_results(tmp_path):
    from hindsight.llm.logger import ConversationLogger

    responses = [
        '```json\n{"tool": "readFile", "path": "a.py", "reason": "x"}\n```',
        "[]",
    ]
    client = FakeClient(responses)
    tools = FakeTools({"readFile": "FILE BODY MARKER"})
    conv_logger = ConversationLogger(str(tmp_path), analyzer="spindump_analysis")
    runner = IterativeRunner(client, conversation_logger=conv_logger)

    await runner.run(stage_4b_analysis("sys"), user_prompt="analyze", tools=tools)

    written = list((tmp_path / "prompts_sent" / "spindump_analysis").glob("*.md"))
    transcript = written[0].read_text(encoding="utf-8")
    assert "readFile" in transcript
    assert "FILE BODY MARKER" in transcript
    assert "## Turn 2" in transcript


@pytest.mark.asyncio
async def test_transcript_written_on_api_error(tmp_path):
    """A failed call must still leave a transcript — otherwise the one run you
    most need to debug is the one with no record."""
    from hindsight.llm.errors import LLMError
    from hindsight.llm.logger import ConversationLogger

    class ExplodingClient(FakeClient):
        async def send(self, system_prompt, messages, *, enable_system_cache=True, cache_ttl="1h"):
            raise LLMError("boom")

    conv_logger = ConversationLogger(str(tmp_path), analyzer="spindump_analysis")
    runner = IterativeRunner(ExplodingClient([]), conversation_logger=conv_logger)

    outcome = await runner.run(stage_4b_analysis("SYSTEM MARKER"), user_prompt="analyze")
    assert outcome.error == "boom"

    written = list((tmp_path / "prompts_sent" / "spindump_analysis").glob("*.md"))
    assert len(written) == 1
    transcript = written[0].read_text(encoding="utf-8")
    assert "SYSTEM MARKER" in transcript
    assert "### ERROR RESPONSE" in transcript
    assert "boom" in transcript
