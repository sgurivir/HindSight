"""Tests for external_input_analyzer.py — tainted_parameters parsing and annotation."""

import asyncio
import json
import logging

import pytest

from hindsight.analyzers.external_input_analyzer import ExternalInputAnalyzer
from hindsight.core.knowledge import KnowledgeStore


class _FakeNavigationServer:
    def get_tool_descriptions(self) -> str:
        return "(code tools)"

    def execute_tool(self, tool_name, params) -> str:
        return json.dumps({"body": f"void {params['symbol_id']}(char *data) {{}}"})


def _make_analyzer(llm_fn=None, callback=None):
    return ExternalInputAnalyzer(
        mcp_server=_FakeNavigationServer(),
        llm_request_fn=llm_fn,
        rate_limit=1000,
        on_result_callback=callback,
    )


def test_parse_batch_response_reads_tainted_parameters():
    analyzer = _make_analyzer()
    batch = [
        {"id": "aaaa1111", "function_name": "handle", "body": "..."},
        {"id": "bbbb2222", "function_name": "format", "body": "..."},
    ]
    text = "```json\n" + json.dumps([
        {"id": "aaaa1111", "ext_input": True, "tainted_parameters": ["data", "length"], "reason": "XPC handler."},
        # A non-source never keeps tainted parameters.
        {"id": "bbbb2222", "ext_input": False, "tainted_parameters": ["x"], "reason": "Pure computation."},
    ]) + "\n```"

    results = analyzer._parse_batch_response(text, batch)

    assert results["handle"] == (True, "XPC handler.", ["data", "length"])
    assert results["format"] == (False, "Pure computation.", [])


def test_single_final_answer_reads_tainted_parameters():
    analyzer = _make_analyzer()
    text = '```json\n{"ext_input": true, "tainted_parameters": ["url"], "reason": "Deep link handler."}\n```'

    assert analyzer._extract_final_answer(text) == (True, "Deep link handler.", ["url"])


# ─── Phase 4: single-function fallback runs through the shared tool-conversation loop ───


@pytest.mark.asyncio
async def test_single_function_fallback_runs_a_tool_call_with_a_brace_in_a_string_argument():
    """Regression: the old regex-based tool extraction split on `}` inside a string argument."""
    seen_tool_args = []
    turn = {"n": 0}

    async def llm(system_prompt, messages):
        turn["n"] += 1
        if turn["n"] == 1:
            return '```json\n{"tool": "runTerminalCmd", "command": "grep -n \'}\' a.m"}\n```'
        return (
            '```json\n{"ext_input": true, "tainted_parameters": ["data"], '
            '"reason": "Handles XPC input."}\n```'
        )

    class _TrackingNavigationServer(_FakeNavigationServer):
        def execute_tool(self, tool_name, params):
            seen_tool_args.append(params)
            return "ok"

    analyzer = ExternalInputAnalyzer(mcp_server=_TrackingNavigationServer(), llm_request_fn=llm, rate_limit=1000)
    result = await analyzer._analyze_single_function("handleXpc")

    assert seen_tool_args == [{"command": "grep -n '}' a.m"}]
    assert result == (True, "Handles XPC input.", ["data"])


@pytest.mark.asyncio
async def test_single_function_fallback_defaults_to_false_on_empty_response():
    async def llm(system_prompt, messages):
        return ""

    analyzer = _make_analyzer(llm)
    result = await analyzer._analyze_single_function("mystery")

    assert result == (False, "Empty LLM response", [])


def test_batch_prompts_ask_for_tainted_parameters():
    analyzer = _make_analyzer()
    system_prompt = analyzer._build_batch_system_prompt()
    user_prompt = analyzer._build_batch_user_prompt(
        [{"id": "aaaa1111", "function_name": "handle", "body": "body with {function_name} text"}]
    )

    assert "TAINTED PARAMETERS" in system_prompt
    assert "<!-- include" not in system_prompt
    assert "`aaaa1111`" in user_prompt and "`handle`" in user_prompt
    assert "body with {function_name} text" in user_prompt


@pytest.mark.asyncio
async def test_analyze_all_passes_tainted_parameters_to_callback_and_tree():
    async def llm(system_prompt, messages):
        function_id = messages[0]["content"].split("## Function ID: `")[1].split("`")[0]
        return "```json\n" + json.dumps(
            [{"id": function_id, "ext_input": True, "tainted_parameters": ["data"], "reason": "IPC."}]
        ) + "\n```"

    persisted = []
    analyzer = _make_analyzer(llm, lambda *args: persisted.append(args))

    results = await analyzer.analyze_all(["handle"])
    tree = analyzer.annotate_call_tree(
        {"call_tree": {"function": "ROOT", "children": [{"function": "handle", "children": []}]}}
    )

    assert results == {"handle": (True, "IPC.", ["data"])}
    assert persisted == [("handle", True, "IPC.", ["data"])]
    assert tree["call_tree"]["children"][0]["tainted_parameters"] == ["data"]


# ─── Phase 6.4: stored summaries in the batch prompt, no knowledge tools ───


@pytest.mark.asyncio
async def test_stored_summaries_appear_in_batch_prompt_and_no_knowledge_tools_offered(tmp_path):
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"), repo_name="demo")
    store.record_learning(
        subject="code", kind="summary", entity_key="x.m::handle",
        summary="parses an XPC message", confidence=0.9, function_name="handle",
    )
    seen_prompts = []

    async def llm(system_prompt, messages):
        seen_prompts.append(messages[0]["content"])
        function_id = messages[0]["content"].split("## Function ID: `")[1].split("`")[0]
        return "```json\n" + json.dumps(
            [{"id": function_id, "ext_input": False, "tainted_parameters": [], "reason": "none"}]
        ) + "\n```"

    analyzer = ExternalInputAnalyzer(
        mcp_server=_FakeNavigationServer(), llm_request_fn=llm, rate_limit=1000, knowledge_store=store,
    )

    await analyzer.analyze_all(["handle"])

    assert any("parses an XPC message" in p for p in seen_prompts)
    assert "lookup_knowledge" not in analyzer._build_batch_system_prompt()
    assert "store_knowledge" not in analyzer._build_batch_system_prompt()
    store.close()


@pytest.mark.asyncio
async def test_no_stored_summaries_block_without_a_knowledge_store():
    seen_prompts = []

    async def llm(system_prompt, messages):
        seen_prompts.append(messages[0]["content"])
        function_id = messages[0]["content"].split("## Function ID: `")[1].split("`")[0]
        return "```json\n" + json.dumps(
            [{"id": function_id, "ext_input": False, "tainted_parameters": [], "reason": "none"}]
        ) + "\n```"

    analyzer = _make_analyzer(llm)
    await analyzer.analyze_all(["handle"])

    assert "Prior knowledge from previous analyses" not in seen_prompts[0]


# ─── Phase 8.7: tracebacks kept on forced failures ─────────────────────────


@pytest.mark.asyncio
async def test_batch_request_failure_logs_with_traceback(caplog):
    async def failing_llm(system_prompt, messages):
        raise RuntimeError("boom")

    analyzer = _make_analyzer(failing_llm)
    with caplog.at_level(logging.ERROR):
        await analyzer.analyze_all(["handle"])

    error_records = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert error_records
    assert any(r.exc_info is not None for r in error_records)


# ─── Phase 8.8: structured concurrency ─────────────────────────────────────


class _Poison(BaseException):
    """A BaseException the per-item handler cannot catch with except Exception."""


@pytest.mark.asyncio
async def test_worker_raising_outside_handler_cancels_siblings_and_raises_exception_group():
    sibling_cancelled = asyncio.Event()

    async def llm(system_prompt, messages):
        if "poison" in messages[0]["content"]:
            raise _Poison("boom")
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            sibling_cancelled.set()
            raise
        return "```json\n[]\n```"

    analyzer = ExternalInputAnalyzer(
        mcp_server=_FakeNavigationServer(), llm_request_fn=llm, rate_limit=1000,
        max_workers=2, batch_size=1,
    )

    with pytest.raises(BaseExceptionGroup) as exc_info:
        await analyzer.analyze_all(["poison", "other"])

    assert any(isinstance(exc, _Poison) for exc in exc_info.value.exceptions)
    assert sibling_cancelled.is_set()
