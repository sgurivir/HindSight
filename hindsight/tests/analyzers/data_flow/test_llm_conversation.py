"""
Tests for llm_conversation.py — the tool-conversation loop shared by the
internal-flow phases, FlowVulnerabilityAnalyzer, SinkAnalyzer and
ExternalInputAnalyzer.

Tool-call and final-answer extraction go through the shared,
string-aware scanner in `hindsight.llm.tool_protocol` /
`hindsight.llm.json_extract`, so a `}` inside a string argument (the bug the
old per-file regexes had) must not split a tool call or final answer apart.
"""

import logging

import pytest

from hindsight.analyzers.data_flow.llm_conversation import (
    ConversationResult,
    run_tool_conversation,
    write_conversation_log,
)


class _FakeRateLimiter:
    def __init__(self):
        self.acquired = 0

    async def acquire(self):
        self.acquired += 1


def _conversation(llm_fn, **overrides):
    kwargs = dict(
        llm_request_fn=llm_fn,
        rate_limiter=_FakeRateLimiter(),
        system_prompt="system",
        user_prompt="user",
        execute_tool=lambda name, args: f"ran {name} with {args}",
        answer_key="findings",
        max_iterations=5,
        final_answer_prompt="Give your final answer now.",
    )
    kwargs.update(overrides)
    return run_tool_conversation(**kwargs)


@pytest.mark.asyncio
async def test_immediate_final_answer_with_no_tool_calls():
    async def llm(system_prompt, messages):
        return '```json\n{"findings": [{"x": 1}]}\n```'

    result = await _conversation(llm)

    assert result.answer == {"findings": [{"x": 1}]}
    assert result.error == ""


@pytest.mark.asyncio
async def test_tool_call_then_final_answer():
    calls = []

    async def llm(system_prompt, messages):
        if len(messages) == 1:
            return '```json\n{"tool": "readFile", "path": "a.m"}\n```'
        calls.append(messages[-1]["content"])
        return '```json\n{"findings": []}\n```'

    def execute_tool(name, args):
        return f"body of {args['path']}"

    result = await _conversation(llm, execute_tool=execute_tool)

    assert result.answer == {"findings": []}
    assert "body of a.m" in calls[0]


@pytest.mark.asyncio
async def test_tool_call_with_closing_brace_inside_a_string_argument():
    """The bug the old per-file regexes had: `}` inside a string argument split the match."""
    seen_args = []

    async def llm(system_prompt, messages):
        if len(messages) == 1:
            return (
                '```json\n'
                '{"tool": "runTerminalCmd", "command": "grep -n \'}\' a.m"}'
                '\n```'
            )
        return '```json\n{"findings": []}\n```'

    def execute_tool(name, args):
        seen_args.append(args)
        return "ok"

    result = await _conversation(llm, execute_tool=execute_tool)

    assert result.answer == {"findings": []}
    assert seen_args == [{"command": "grep -n '}' a.m"}]


@pytest.mark.asyncio
async def test_nested_object_tool_argument_is_parsed_whole():
    seen_args = []

    async def llm(system_prompt, messages):
        if len(messages) == 1:
            return '```json\n{"tool": "search", "filters": {"kind": "func", "depth": 2}}\n```'
        return '```json\n{"findings": []}\n```'

    def execute_tool(name, args):
        seen_args.append(args)
        return "ok"

    await _conversation(llm, execute_tool=execute_tool)

    assert seen_args == [{"filters": {"kind": "func", "depth": 2}}]


@pytest.mark.asyncio
async def test_bare_json_without_a_fence_is_also_recognized():
    async def llm(system_prompt, messages):
        return 'Here is my answer: {"findings": [{"y": 2}]} — done.'

    result = await _conversation(llm)

    assert result.answer == {"findings": [{"y": 2}]}


@pytest.mark.asyncio
async def test_forced_final_answer_after_max_iterations():
    final_prompts_seen = []

    async def llm(system_prompt, messages):
        if messages[-1]["content"] == "Give your final answer now.":
            final_prompts_seen.append(True)
            return '```json\n{"findings": [{"z": 3}]}\n```'
        return '```json\n{"tool": "lookAround"}\n```'

    result = await _conversation(llm, max_iterations=2)

    assert final_prompts_seen == [True]
    assert result.answer == {"findings": [{"z": 3}]}


@pytest.mark.asyncio
async def test_empty_response_fails_with_no_answer():
    async def llm(system_prompt, messages):
        return ""

    result = await _conversation(llm)

    assert result.answer is None
    assert result.error == "Empty LLM response"


@pytest.mark.asyncio
async def test_no_tool_and_no_answer_fails_without_retrying():
    async def llm(system_prompt, messages):
        return "I cannot decide."

    result = await _conversation(llm)

    assert result.answer is None
    assert "No final answer or tool request" in result.error


@pytest.mark.asyncio
async def test_llm_exception_is_logged_with_traceback(caplog):
    async def llm(system_prompt, messages):
        raise RuntimeError("boom")

    with caplog.at_level(logging.ERROR):
        result = await _conversation(llm)

    assert result.answer is None
    assert "LLM request failed" in result.error
    error_records = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert error_records and any(r.exc_info is not None for r in error_records)


@pytest.mark.asyncio
async def test_cancelled_error_propagates():
    import asyncio

    async def llm(system_prompt, messages):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await _conversation(llm)


def test_write_conversation_log_writes_a_markdown_file(tmp_path):
    result = ConversationResult(
        answer={"findings": []},
        turns=[{"user_content": "hello", "response": "world"}],
    )

    path = write_conversation_log(str(tmp_path), 1, "my unit:key", "system prompt text", result)

    assert path is not None
    content = (tmp_path / "0001_my_unit_key.md").read_text()
    assert "system prompt text" in content
    assert "hello" in content and "world" in content


def test_write_conversation_log_without_a_prompts_dir_is_a_no_op():
    result = ConversationResult(answer=None)
    assert write_conversation_log(None, 1, "x", "system", result) is None
