"""Client-count probes — Phase 0 of
`docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`.

Records how many `httpx.AsyncClient` instances a run creates today, using
`httpx_client_counter` (`hindsight/tests/conftest.py`). The audit's headline
claim is that the core per-session path is already sound (one pooled client
per `AnalysisSession`) and the defects sit at the edges: `SyncStageRunner`
(`hindsight/llm/sync_bridge.py`) builds a fresh `AsyncLLMClient` per call, and
nothing stops a pipeline from invoking it once per function.

Driving `CodePipeline`/`DiffPipeline` through a full call-graph with a
scripted fake LLM (as `test_pipeline_code.py` / `test_pipeline_diff.py` do)
would only prove the main analysis calls stay on the session's single client
— useful, but it says nothing about the sync-bridge edge, because those
tests substitute a `FakeLLM` that never touches `httpx` at all. So this file
probes two things separately, at the narrowest point that exercises real
`httpx.AsyncClient` construction:

  1. The "sound core" claim: one real `AnalysisSession` driving many `send()`
     calls creates exactly one `httpx.AsyncClient` (covers code, diff, and
     trace pipelines alike — they all build their session the same way via
     `AnalysisSession.create`).
  2. The edges: `CodePipeline._apply_issue_filter` / `DiffPipeline.
     _apply_issue_filter` invoked once per function (simulating one pipeline
     run analyzing several functions) each spin up their own client via the
     `SyncStageRunner` bridge — exactly what `LLMBasedFilter._llm_filter_issues`
     and `LLMResponseChallenger` do in production (`issue_filter/llm_filter.py`,
     `issue_filter/response_challenger.py`). `_apply_issue_filter` does not
     touch `self.session`/`self.sink`, so the pipeline objects below are
     built with those fields unused (`None`) — the narrowest realistic entry
     point for this specific defect.
  3. The trace pre-pass: `FileNameExtractorFromTrace.extract_file_names`
     (`hindsight/core/trace_util/file_name_extractor_from_trace.py`) spins up
     its own client per call via `one_shot_text_sync`, and
     `trace_analyzer.py` calls it once per trace *before* the session (and
     its single pooled client) exists.

Phase 2 tightens all of these to reuse the session's one client.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import httpx
import pytest

from hindsight.core.trace_util.file_name_extractor_from_trace import FileNameExtractorFromTrace
from hindsight.llm import SyncStageRunner
from hindsight.llm.bedrock import LLMClientConfig
from hindsight.llm.stages import stage_trivial_filter
from hindsight.orchestration import AnalysisContext, AnalysisSession
from hindsight.orchestration.pipeline_code import CodePipeline
from hindsight.orchestration.pipeline_diff import DiffPipeline


def _canned_response(content: Any) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": json.dumps(content) if not isinstance(content, str) else content}}],
            "usage": {"input_tokens": 10, "output_tokens": 5},
        },
    )


def _trivial_filter_handler(request: httpx.Request) -> httpx.Response:
    return _canned_response({"result": False})


def _file_names_handler(request: httpx.Request) -> httpx.Response:
    return _canned_response(["Foo.swift"])


def _build_session(tmp_path) -> AnalysisSession:
    repo = tmp_path / "repo"
    repo.mkdir()
    ctx = AnalysisContext.from_config(
        repo_path=str(repo),
        config={"model": "claude-sonnet-4-5", "max_analysis_workers": 2},
        output_base_dir=str(tmp_path / "out"),
        api_key="dummy",
    )
    return AnalysisSession.create(ctx)


def _bridging_issue_filter(client_config: LLMClientConfig):
    """A sync `issue_filter` built the same way `LLMBasedFilter._llm_filter_issues`
    builds one: a fresh `SyncStageRunner` per call, driving `stage_trivial_filter`.
    """

    def issue_filter(issues: List[Dict[str, Any]], _context: Optional[str]) -> List[Dict[str, Any]]:
        runner = SyncStageRunner(client_config)
        prompts = [json.dumps(issue) for issue in issues]
        verdicts = runner.run_many(stage_trivial_filter("You are a trivial-issue filter."), prompts)
        return [
            issue
            for issue, verdict in zip(issues, verdicts)
            if not (isinstance(verdict, dict) and verdict.get("result") is True)
        ]

    return issue_filter


# ----------------------------------------------------------------------
# 1. The sound core: one AnalysisSession -> one httpx.AsyncClient, no matter
#    how many stage calls go through it. Code, diff, and trace pipelines all
#    share this construction path (`AnalysisSession.create`).
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_one_session_reuses_one_http_client_across_many_sends(tmp_path, httpx_client_counter):
    counter = httpx_client_counter(handler=_trivial_filter_handler)
    async with _build_session(tmp_path) as session:
        for _ in range(5):
            await session.llm.send(
                system_prompt="sp",
                messages=[{"role": "user", "content": "hi"}],
            )
    assert counter.count == 1


# ----------------------------------------------------------------------
# 2. The edge: the sync-bridge issue filter, called once per function.
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_code_pipeline_issue_filter_spins_one_client_per_call(httpx_client_counter):
    counter = httpx_client_counter(handler=_trivial_filter_handler)
    client_config = LLMClientConfig(api_url="http://fake", model="claude-sonnet-4-5", max_tokens=1000, api_key="dummy")
    # `_apply_issue_filter` reads only `self.issue_filter`; `session`/`sink`
    # are irrelevant to this probe.
    pipeline = CodePipeline(session=None, sink=None, issue_filter=_bridging_issue_filter(client_config))

    issues = [{"issue": "maybe trivial"}]
    for _ in range(3):  # 3 functions analyzed in one pipeline run
        await pipeline._apply_issue_filter(issues, None)

    # Today's count: one fresh client per call. Phase 2.1 (`afilter_issues`)
    # should bring this down to 0 extra clients (the filter reuses the
    # session's client instead of bridging to a new one).
    assert counter.count == 3


@pytest.mark.asyncio
async def test_diff_pipeline_issue_filter_spins_one_client_per_call(httpx_client_counter):
    counter = httpx_client_counter(handler=_trivial_filter_handler)
    client_config = LLMClientConfig(api_url="http://fake", model="claude-sonnet-4-5", max_tokens=1000, api_key="dummy")
    pipeline = DiffPipeline(session=None, sink=None, issue_filter=_bridging_issue_filter(client_config))

    issues = [{"issue": "maybe trivial"}]
    for _ in range(2):  # 2 affected functions analyzed in one pipeline run
        await pipeline._apply_issue_filter(issues, None)

    assert counter.count == 2


# ----------------------------------------------------------------------
# 3. The edge: the trace file-name-extraction pre-pass, once per trace.
# ----------------------------------------------------------------------


def test_trace_file_name_extractor_spins_one_client_per_trace(httpx_client_counter):
    counter = httpx_client_counter(handler=_file_names_handler)
    extractor = FileNameExtractorFromTrace({
        "api_key": "dummy",
        "api_end_point": "http://fake",
        "model": "claude-sonnet-4-5",
    })

    for _ in range(3):  # 3 traces processed by one analyzer run
        names = extractor.extract_file_names("sample trace content")
        assert names == ["Foo.swift"]

    # Today's count: one client per trace, created before the session (and
    # its single pooled client) even exists. Phase 2.2 moves this pre-pass
    # inside the async pipeline, running on the session's client.
    assert counter.count == 3


# ----------------------------------------------------------------------
# 4. Phase 2.1 / 2.2 fixed: the same edges, driven through the new async
#    APIs on the session's one client instead of the sync bridge. These
#    assert the tightened count the module docstring promises.
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_code_pipeline_issue_filter_object_reuses_session_client(tmp_path, httpx_client_counter):
    from hindsight.issue_filter.unified_issue_filter import UnifiedIssueFilter

    counter = httpx_client_counter(handler=_trivial_filter_handler)
    issue_filter = UnifiedIssueFilter(api_key="real-key", config={}, dropped_issues_dir=str(tmp_path))

    async with _build_session(tmp_path) as session:
        pipeline = CodePipeline(session=session, sink=None, issue_filter=issue_filter)
        issues = [{"issue": "maybe trivial", "category": "logicBug"}]
        for _ in range(3):  # 3 functions analyzed in one pipeline run
            await pipeline._apply_issue_filter(issues, None)

    # Phase 2.1: `afilter_issues` runs on `session.llm` — no extra clients.
    assert counter.count == 1


@pytest.mark.asyncio
async def test_diff_pipeline_issue_filter_object_reuses_session_client(tmp_path, httpx_client_counter):
    from hindsight.issue_filter.unified_issue_filter import UnifiedIssueFilter

    counter = httpx_client_counter(handler=_trivial_filter_handler)
    issue_filter = UnifiedIssueFilter(api_key="real-key", config={}, dropped_issues_dir=str(tmp_path))

    async with _build_session(tmp_path) as session:
        pipeline = DiffPipeline(session=session, sink=None, issue_filter=issue_filter)
        issues = [{"issue": "maybe trivial", "category": "logicBug"}]
        for _ in range(2):  # 2 affected functions analyzed in one pipeline run
            await pipeline._apply_issue_filter(issues, None)

    assert counter.count == 1


@pytest.mark.asyncio
async def test_trace_file_name_extractor_async_reuses_session_client(tmp_path, httpx_client_counter):
    counter = httpx_client_counter(handler=_file_names_handler)
    extractor = FileNameExtractorFromTrace({"api_key": "dummy", "api_end_point": "http://fake", "model": "claude-sonnet-4-5"})

    async with _build_session(tmp_path) as session:
        for _ in range(3):  # 3 traces processed by one analyzer run
            paths = await extractor.aget_all_file_paths("sample trace content", llm=session.llm)
            assert paths == []  # "Foo.swift" is not on disk; path-matching legitimately finds nothing

    # Phase 2.2: `aget_all_file_paths` runs on `session.llm` — no extra clients.
    assert counter.count == 1

