"""End-to-end tests for `SpindumpPipeline` with a fake LLM client.

Modeled on `test_pipeline_trace.py`, adapted to the per-thread spindump
workflow:
  - Stage Sa → Sb → Sc happy path on a single thread
  - Cache callback short-circuits Sa/Sb/Sc
  - Sc rejects an issue with `valid=false, low_confidence=false`
  - Sc keeps an issue with `low_confidence=true` (annotated)
  - Sc verdict failure keeps the issue with `low_confidence=true`
  - Per-thread failure isolation
  - publish_callback invoked once per successful thread
  - Token callback fires per LLM call
  - Empty work list completes cleanly
  - Annotation stamps `spindump_id` + `Callstack` + thread identity
  - Resolved files and grep seeds reach the Stage Sa prompt
  - An empty Sb result (the common case for an idle thread) is a success
  - `category` is normalized so the Level 1 filter cannot silently drop a
    finding whose category the model omitted or misspelled
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

import pytest

from hindsight.llm import AsyncLLMClient, LLMResponse
from hindsight.llm.bedrock import LLMClientConfig
from hindsight.orchestration import (
    DEFAULT_SPINDUMP_CATEGORY,
    SPINDUMP_CATEGORIES,
    AnalysisContext,
    AnalysisSession,
    SpindumpPipeline,
    SpindumpWork,
    normalize_spindump_category,
)


# ----------------------------------------------------------------------
# Fakes
# ----------------------------------------------------------------------


class FakeSpindumpLLM(AsyncLLMClient):
    """Routes by user-message content. Sa, Sb, and Sc each have a
    distinctive marker in their user prompt:

        Sa: "## Spindump Thread"
        Sb: "## Context Bundle"
        Sc: "## Issue to Validate"
    """

    def __init__(
        self,
        *,
        sa_responses: Optional[List[str]] = None,
        sb_responses: Optional[List[str]] = None,
        sc_responses: Optional[List[str]] = None,
    ):
        self.config = LLMClientConfig(
            api_url="http://fake", model="claude-sonnet-4-5", max_tokens=64000
        )
        self._sa = list(sa_responses or [])
        self._sb = list(sb_responses or [])
        self._sc = list(sc_responses or [])
        self.calls: List[str] = []  # "sa" | "sb" | "sc"
        self.prompts: List[str] = []

    async def send(
        self, system_prompt, messages, *, enable_system_cache=True, cache_ttl="1h"
    ) -> LLMResponse:
        user_first = ""
        if messages:
            content = messages[0].get("content", "")
            if isinstance(content, str):
                user_first = content
        self.prompts.append(user_first)

        if "## Issue to Validate" in user_first:
            stage = "sc"
            text = self._sc.pop(0) if self._sc else '{"valid": true}'
        elif "## Context Bundle" in user_first:
            stage = "sb"
            text = self._sb.pop(0) if self._sb else "[]"
        else:
            stage = "sa"
            text = self._sa.pop(0) if self._sa else "{}"
        self.calls.append(stage)

        return LLMResponse(
            text=text,
            input_tokens=100,
            output_tokens=50,
            raw={
                "choices": [{"message": {"content": text}}],
                "usage": {"input_tokens": 100, "output_tokens": 50},
            },
        )

    async def aclose(self) -> None:
        pass


# ----------------------------------------------------------------------
# Fixtures + helpers
# ----------------------------------------------------------------------


@pytest.fixture
def session(tmp_path):
    ctx = AnalysisContext.from_config(
        repo_path=str(tmp_path / "repo"),
        config={"model": "claude-sonnet-4-5", "max_analysis_workers": 2},
        output_base_dir=str(tmp_path / "out"),
        api_key="dummy",
    )
    return AnalysisSession.create(ctx, analyzer_name="spindump_analysis")


@pytest.fixture
def session_serial(tmp_path):
    """Single-worker session for tests that need deterministic ordering."""
    ctx = AnalysisContext.from_config(
        repo_path=str(tmp_path / "repo"),
        config={"model": "claude-sonnet-4-5", "max_analysis_workers": 1},
        output_base_dir=str(tmp_path / "out"),
        api_key="dummy",
    )
    return AnalysisSession.create(ctx, analyzer_name="spindump_analysis")


def _make_work(
    index: int,
    *,
    process_name: str = "abm-helper",
    thread_id: Optional[str] = None,
    call_path: Optional[List[str]] = None,
    resolved_files: Optional[List[str]] = None,
    unresolved: Optional[List[str]] = None,
) -> SpindumpWork:
    call_path = call_path or ["start", "CFRunLoopRun", "HelperServer::isBusy"]
    thread_id = thread_id or f"0x{index + 1:x}"
    signature = f"{process_name} [208] thread {thread_id}\n" + "\n".join(
        "  " * i + name for i, name in enumerate(call_path)
    )
    prompt_content = (
        "## Process\n\n- Name: "
        + process_name
        + "\n\n## Callstack tree\n\n```\n"
        + "\n".join(f"{'  ' * i}500  {name}" for i, name in enumerate(call_path))
        + "\n```\n"
    )
    return SpindumpWork(
        process_name=process_name,
        pid=208,
        thread_id=thread_id,
        thread_label="com.apple.main-thread",
        prompt_content=prompt_content,
        callstack_data={"sample_count": 500, "thread_id": thread_id},
        symbol_hints=tuple(call_path),
        signature_text=signature,
        spindump_id=f"spindump_{process_name}_{thread_id}",
        resolved_files=tuple(resolved_files or []),
        unresolved_identifiers=tuple(unresolved or []),
        sample_count=500,
    )


def _bundle_for(call_path: List[str]) -> str:
    return json.dumps(
        {
            "call_path": call_path,
            "hot_branch_samples": 2,
            "functions": {
                call_path[-1]: {
                    "function_name": call_path[-1],
                    "file_path": "Sources/HelperServer.mm",
                    "source": "void isBusy() {}",
                    "start_line": 200,
                    "end_line": 220,
                }
            },
        }
    )


def _issue(*, function_name: str = "HelperServer::isBusy", line: int = 212) -> Dict[str, Any]:
    return {
        "file": "HelperServer.mm",
        "file_path": "Sources/HelperServer.mm",
        "function_name": function_name,
        "functionName": function_name,
        "line_number": str(line),
        "severity": "critical",
        "issue": f"main thread blocks in {function_name}",
        "description": "unbounded dispatch_group_wait on the main thread",
        "suggestion": "use dispatch_group_notify instead",
        "category": "concurrency",
        "issueType": "main-thread-blocking",
    }


# ----------------------------------------------------------------------
# Happy path: Sa → Sb → Sc-pass for every issue
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_analyze_threads_happy_path(session):
    work = [_make_work(0, call_path=["A", "B"])]
    fake = FakeSpindumpLLM(
        sa_responses=[_bundle_for(["A", "B"])],
        sb_responses=[json.dumps([_issue(function_name="B")])],
        sc_responses=['{"valid": true}'],
    )
    session.llm = fake

    pipeline = SpindumpPipeline(session)
    async with session:
        summary = await pipeline.analyze_threads(work)

    assert summary.error is None
    assert summary.pipeline == "spindump"
    assert summary.selected == 1
    assert summary.successful == 1
    assert summary.failed == 0
    assert summary.cached == 0
    assert fake.calls == ["sa", "sb", "sc"]


@pytest.mark.asyncio
async def test_empty_findings_is_a_success_not_a_failure(session):
    """Most spindump threads are idle; `[]` from Sb is the expected outcome."""
    work = [_make_work(0, call_path=["A"])]
    fake = FakeSpindumpLLM(sa_responses=[_bundle_for(["A"])], sb_responses=["[]"])
    session.llm = fake

    published: List[List[Dict[str, Any]]] = []

    async def _publish(_w: SpindumpWork, issues: List[Dict[str, Any]]) -> bool:
        published.append(list(issues))
        return True

    pipeline = SpindumpPipeline(session, publish_callback=_publish)
    async with session:
        summary = await pipeline.analyze_threads(work)

    assert summary.successful == 1
    assert summary.failed == 0
    assert published == [[]]
    # Sc must not run when there are no issues to validate.
    assert fake.calls == ["sa", "sb"]


# ----------------------------------------------------------------------
# Event sequence
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_emits_full_event_sequence_with_spindump_pipeline_tag(session):
    work = [_make_work(0, call_path=["A", "B"])]
    fake = FakeSpindumpLLM(sa_responses=[_bundle_for(["A", "B"])], sb_responses=["[]"])
    session.llm = fake

    received: List[Any] = []
    pipeline = SpindumpPipeline(session)
    async with session:
        session.subscribe(received.append)
        summary = await pipeline.analyze_threads(work)

    assert summary.error is None
    types = [e.type for e in received]
    assert types[0] == "run_started"
    assert types[-1] == "run_completed"
    assert "function_started" in types and "function_complete" in types
    assert all(e.pipeline == "spindump" for e in received)


@pytest.mark.asyncio
async def test_function_name_slot_carries_the_spindump_id(session):
    work = [_make_work(0, process_name="abm-helper", thread_id="0xcb3")]
    session.llm = FakeSpindumpLLM(
        sa_responses=[_bundle_for(["A"])], sb_responses=["[]"]
    )

    started: List[Any] = []
    pipeline = SpindumpPipeline(session)
    async with session:
        session.subscribe(
            lambda e: started.append(e) if e.type == "function_started" else None
        )
        await pipeline.analyze_threads(work)

    assert started[0].function_name == "spindump_abm-helper_0xcb3"


# ----------------------------------------------------------------------
# Stage Sa prompt construction
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolved_files_and_grep_seeds_reach_the_sa_prompt(session):
    work = [
        _make_work(
            0,
            resolved_files=["Sources/HelperServer.mm"],
            unresolved=["ABMSampleStore"],
        )
    ]
    fake = FakeSpindumpLLM(sa_responses=[_bundle_for(["A"])], sb_responses=["[]"])
    session.llm = fake

    pipeline = SpindumpPipeline(session)
    async with session:
        await pipeline.analyze_threads(work)

    sa_prompt = fake.prompts[0]
    assert "## Spindump Thread" in sa_prompt
    assert "## Known File Paths" in sa_prompt
    assert "- Sources/HelperServer.mm" in sa_prompt
    assert "## Symbols with no file match — grep for these" in sa_prompt
    assert "- ABMSampleStore" in sa_prompt


@pytest.mark.asyncio
async def test_sa_prompt_omits_empty_blocks(session):
    """A thread with no resolved files must not carry an empty heading."""
    work = [_make_work(0)]
    fake = FakeSpindumpLLM(sa_responses=[_bundle_for(["A"])], sb_responses=["[]"])
    session.llm = fake

    pipeline = SpindumpPipeline(session)
    async with session:
        await pipeline.analyze_threads(work)

    sa_prompt = fake.prompts[0]
    assert "## Known File Paths" not in sa_prompt
    assert "grep for these" not in sa_prompt


@pytest.mark.asyncio
async def test_sb_prompt_includes_the_original_frame_tree(session):
    """Sb needs the tree to cite sample-count evidence, not just the bundle."""
    work = [_make_work(0, call_path=["A", "B"])]
    fake = FakeSpindumpLLM(sa_responses=[_bundle_for(["A", "B"])], sb_responses=["[]"])
    session.llm = fake

    pipeline = SpindumpPipeline(session)
    async with session:
        await pipeline.analyze_threads(work)

    sb_prompt = fake.prompts[1]
    assert "## Context Bundle" in sb_prompt
    assert "## Original thread" in sb_prompt
    assert "## Callstack tree" in sb_prompt


# ----------------------------------------------------------------------
# Cache callback short-circuits Sa/Sb/Sc
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cache_callback_short_circuits(session):
    fake = FakeSpindumpLLM()
    session.llm = fake

    async def _hit(_work: SpindumpWork) -> bool:
        return True

    pipeline = SpindumpPipeline(session, cache_check_callback=_hit)
    async with session:
        summary = await pipeline.analyze_threads([_make_work(0)])

    assert summary.selected == 1
    assert summary.cached == 1
    assert summary.successful == 0
    assert summary.failed == 0
    assert fake.calls == []


@pytest.mark.asyncio
async def test_cache_check_failure_falls_through_to_analysis(session):
    """A broken registry must not silently skip every thread."""
    fake = FakeSpindumpLLM(sa_responses=[_bundle_for(["A"])], sb_responses=["[]"])
    session.llm = fake

    async def _boom(_work: SpindumpWork) -> bool:
        raise RuntimeError("registry unavailable")

    pipeline = SpindumpPipeline(session, cache_check_callback=_boom)
    async with session:
        summary = await pipeline.analyze_threads([_make_work(0)])

    assert summary.cached == 0
    assert summary.successful == 1
    assert fake.calls == ["sa", "sb"]


# ----------------------------------------------------------------------
# Stage Sc verdicts
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sc_confident_rejection_drops_issue(session):
    work = [_make_work(0, call_path=["A"])]
    session.llm = FakeSpindumpLLM(
        sa_responses=[_bundle_for(["A"])],
        sb_responses=[json.dumps([_issue()])],
        sc_responses=[
            '{"valid": false, "low_confidence": false, '
            '"reason": "only evidence is a CoreFoundation frame"}'
        ],
    )

    published: List[List[Dict[str, Any]]] = []

    async def _publish(_w: SpindumpWork, issues: List[Dict[str, Any]]) -> bool:
        published.append(list(issues))
        return True

    pipeline = SpindumpPipeline(session, publish_callback=_publish)
    async with session:
        summary = await pipeline.analyze_threads(work)

    assert summary.successful == 1
    assert published == [[]]


@pytest.mark.asyncio
async def test_sc_low_confidence_annotates_issue(session):
    work = [_make_work(0, call_path=["A"])]
    session.llm = FakeSpindumpLLM(
        sa_responses=[_bundle_for(["A"])],
        sb_responses=[json.dumps([_issue()])],
        sc_responses=['{"valid": false, "low_confidence": true, "reason": "unsure"}'],
    )

    published: List[List[Dict[str, Any]]] = []

    async def _publish(_w: SpindumpWork, issues: List[Dict[str, Any]]) -> bool:
        published.append(list(issues))
        return True

    pipeline = SpindumpPipeline(session, publish_callback=_publish)
    async with session:
        await pipeline.analyze_threads(work)

    assert len(published) == 1 and len(published[0]) == 1
    kept = published[0][0]
    assert kept["validation"]["low_confidence"] is True
    assert kept["validation"]["reason"] == "unsure"


@pytest.mark.asyncio
async def test_sc_unparseable_keeps_issue_with_low_confidence(session):
    """A flaky validator must never silently drop a real finding."""
    work = [_make_work(0, call_path=["A"])]
    session.llm = FakeSpindumpLLM(
        sa_responses=[_bundle_for(["A"])],
        sb_responses=[json.dumps([_issue()])],
        sc_responses=["I can't help with that."] * 25,
    )

    published: List[List[Dict[str, Any]]] = []

    async def _publish(_w: SpindumpWork, issues: List[Dict[str, Any]]) -> bool:
        published.append(list(issues))
        return True

    pipeline = SpindumpPipeline(session, publish_callback=_publish)
    async with session:
        await pipeline.analyze_threads(work)

    assert len(published) == 1 and len(published[0]) == 1
    assert published[0][0].get("validation", {}).get("low_confidence") is True


# ----------------------------------------------------------------------
# Failure isolation
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_per_thread_failure_isolated(session_serial):
    """One thread's Stage Sa fails irrecoverably; another succeeds."""

    class _KeyedLLM(AsyncLLMClient):
        def __init__(self):
            self.config = LLMClientConfig(
                api_url="http://fake", model="claude-sonnet-4-5", max_tokens=64000
            )

        async def send(
            self, system_prompt, messages, *, enable_system_cache=True, cache_ttl="1h"
        ) -> LLMResponse:
            user = messages[0].get("content", "") if messages else ""
            if "## Context Bundle" in user:
                text = "[]"
            elif "## Issue to Validate" in user:
                text = '{"valid": true}'
            elif "BAD-THREAD-FN" in user:
                text = "I cannot help with that."
            else:
                text = _bundle_for(["good_fn"])
            return LLMResponse(
                text=text,
                input_tokens=100,
                output_tokens=50,
                raw={
                    "choices": [{"message": {"content": text}}],
                    "usage": {"input_tokens": 100, "output_tokens": 50},
                },
            )

        async def aclose(self) -> None:
            pass

    bad = _make_work(0, thread_id="0xbad", call_path=["BAD-THREAD-FN"])
    good = _make_work(1, thread_id="0x900d", call_path=["good_fn"])
    session_serial.llm = _KeyedLLM()

    failures: List[Any] = []
    pipeline = SpindumpPipeline(session_serial)
    async with session_serial:
        session_serial.subscribe(
            lambda e: failures.append(e) if e.type == "function_failed" else None
        )
        summary = await pipeline.analyze_threads([bad, good])

    assert summary.error is None
    assert summary.successful == 1
    assert summary.failed == 1
    assert len(failures) == 1
    assert failures[0].function_name == "spindump_abm-helper_0xbad"


# ----------------------------------------------------------------------
# Publishing
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_publish_callback_invoked_per_thread(session):
    work = [
        _make_work(0, thread_id="0xa", call_path=["A"]),
        _make_work(1, thread_id="0xb", call_path=["B"]),
    ]
    session.llm = FakeSpindumpLLM(
        sa_responses=[_bundle_for(["A"]), _bundle_for(["B"])],
        sb_responses=["[]", "[]"],
    )

    seen: List[str] = []

    async def _publish(w: SpindumpWork, _issues: List[Dict[str, Any]]) -> bool:
        seen.append(w.spindump_id)
        return True

    pipeline = SpindumpPipeline(session, publish_callback=_publish)
    async with session:
        summary = await pipeline.analyze_threads(work)

    assert summary.successful == 2
    assert sorted(seen) == ["spindump_abm-helper_0xa", "spindump_abm-helper_0xb"]


@pytest.mark.asyncio
async def test_publish_failure_marks_function_failed(session):
    work = [_make_work(0, call_path=["A"])]
    session.llm = FakeSpindumpLLM(sa_responses=[_bundle_for(["A"])], sb_responses=["[]"])

    async def _publish(_w: SpindumpWork, _issues: List[Dict[str, Any]]) -> bool:
        return False

    failed_events: List[Any] = []
    pipeline = SpindumpPipeline(session, publish_callback=_publish)
    async with session:
        session.subscribe(
            lambda e: failed_events.append(e) if e.type == "function_failed" else None
        )
        summary = await pipeline.analyze_threads(work)

    assert summary.successful == 0
    assert summary.failed == 1
    assert failed_events[0].stage == "publish"


# ----------------------------------------------------------------------
# Token callback / empty input
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_token_callback_called_per_llm_call(session):
    session.llm = FakeSpindumpLLM(
        sa_responses=[_bundle_for(["A"])],
        sb_responses=[json.dumps([_issue()])],
        sc_responses=['{"valid": true}'],
    )

    samples: List[Tuple[int, int]] = []
    pipeline = SpindumpPipeline(session, token_callback=lambda i, o: samples.append((i, o)))
    async with session:
        await pipeline.analyze_threads([_make_work(0, call_path=["A"])])

    assert len(samples) == 3
    assert all(i > 0 and o > 0 for i, o in samples)


@pytest.mark.asyncio
async def test_empty_work_list_completes_cleanly(session):
    session.llm = FakeSpindumpLLM()

    received: List[str] = []
    pipeline = SpindumpPipeline(session)
    async with session:
        session.subscribe(lambda e: received.append(e.type))
        summary = await pipeline.analyze_threads([])

    assert summary.selected == 0
    assert summary.successful == 0
    assert summary.failed == 0
    assert received == ["run_started", "run_completed"]


# ----------------------------------------------------------------------
# Issue annotation
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_issues_annotated_with_thread_identity_and_callstack(session):
    work = [_make_work(0, thread_id="0xcb3", call_path=["Top", "Leaf"])]
    session.llm = FakeSpindumpLLM(
        sa_responses=[_bundle_for(["Top", "Leaf"])],
        sb_responses=[json.dumps([_issue(function_name="Leaf")])],
        sc_responses=['{"valid": true}'],
    )

    received: List[Dict[str, Any]] = []

    async def _publish(_w: SpindumpWork, issues: List[Dict[str, Any]]) -> bool:
        received.extend(issues)
        return True

    pipeline = SpindumpPipeline(session, publish_callback=_publish)
    async with session:
        await pipeline.analyze_threads(work)

    assert len(received) == 1
    issue = received[0]
    assert issue["spindump_id"] == "spindump_abm-helper_0xcb3"
    assert issue["process_name"] == "abm-helper"
    assert issue["pid"] == 208
    assert issue["thread_id"] == "0xcb3"
    assert issue["thread_label"] == "com.apple.main-thread"
    assert issue["sample_count"] == 500
    assert issue["Callstack"].startswith("abm-helper [208] thread 0xcb3")
    assert issue["original_callstack"]["sample_count"] == 500


@pytest.mark.asyncio
async def test_annotation_does_not_clobber_llm_supplied_fields(session):
    """`setdefault` semantics: a field the model already filled in wins."""
    issue = _issue()
    issue["process_name"] = "explicitly-set-by-model"
    work = [_make_work(0, call_path=["A"])]
    session.llm = FakeSpindumpLLM(
        sa_responses=[_bundle_for(["A"])],
        sb_responses=[json.dumps([issue])],
        sc_responses=['{"valid": true}'],
    )

    received: List[Dict[str, Any]] = []

    async def _publish(_w: SpindumpWork, issues: List[Dict[str, Any]]) -> bool:
        received.extend(issues)
        return True

    pipeline = SpindumpPipeline(session, publish_callback=_publish)
    async with session:
        await pipeline.analyze_threads(work)

    assert received[0]["process_name"] == "explicitly-set-by-model"


# ----------------------------------------------------------------------
# SpindumpWork helpers
# ----------------------------------------------------------------------


def test_display_file_path_prefers_a_resolved_repo_file():
    work = _make_work(0, resolved_files=["Sources/HelperServer.mm"])
    assert work.display_file_path == "Sources/HelperServer.mm"


def test_display_file_path_falls_back_to_thread_identity():
    work = _make_work(0, thread_id="0xcb3")
    assert work.display_file_path == "abm-helper[208]:com.apple.main-thread"


def test_frame_identities_shaped_for_prior_knowledge_lookup():
    work = _make_work(0, call_path=["A", "B"])
    assert work.frame_identities() == [("A", None, None), ("B", None, None)]


# ----------------------------------------------------------------------
# Category normalization
#
# Regression guard for a silent data-loss bug: Sb returned a real finding
# with no `category`, and the shared Level 1 `CategoryBasedFilter` (which
# only allows a named set) discarded it, so the run reported zero
# improvements while the transcript showed a finding.
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, issue_type, expected",
    [
        ("concurrency", "main-thread-blocking", "concurrency"),
        ("performance", "sync-ipc", "performance"),
        ("memoryManagement", "leak", "memoryManagement"),
        ("resourceManagement", "wakeups", "resourceManagement"),
        # Missing / blank → default so the Level 1 filter keeps the finding.
        (None, None, "performance"),
        ("", None, "performance"),
        ("   ", None, "performance"),
        # Near-miss spellings and separators.
        ("Performance", None, "performance"),
        ("memory_management", None, "memoryManagement"),
        ("memory", None, "memoryManagement"),
        ("main-thread-blocking", None, "concurrency"),
        ("threading", None, "concurrency"),
        # Off-vocabulary category, but `issueType` disambiguates.
        (None, "priority-inversion", "concurrency"),
        ("no_category", "lock-contention", "concurrency"),
        # Nothing usable at all → default, never dropped.
        ("codeQuality", "something-unmapped", "performance"),
        (42, None, "performance"),
    ],
)
def test_normalize_spindump_category(raw, issue_type, expected):
    assert (
        normalize_spindump_category(raw, issue_type=issue_type, spindump_id="s")
        == expected
    )


@pytest.mark.asyncio
async def test_issue_missing_category_gets_a_filterable_default(session):
    """The exact shape Sb produced in the field: every schema field except
    `category` and `issueType`."""
    issue = _issue()
    issue.pop("category")
    issue.pop("issueType")
    work = [_make_work(0, call_path=["A"])]
    session.llm = FakeSpindumpLLM(
        sa_responses=[_bundle_for(["A"])],
        sb_responses=[json.dumps([issue])],
        sc_responses=['{"valid": true}'],
    )

    received: List[Dict[str, Any]] = []

    async def _publish(_w: SpindumpWork, issues: List[Dict[str, Any]]) -> bool:
        received.extend(issues)
        return True

    pipeline = SpindumpPipeline(session, publish_callback=_publish)
    async with session:
        await pipeline.analyze_threads(work)

    assert len(received) == 1
    assert received[0]["category"] == "performance"
    assert received[0]["category"] in SPINDUMP_CATEGORIES


@pytest.mark.asyncio
async def test_annotation_canonicalizes_an_off_vocabulary_category(session):
    """Unlike the other annotated fields, `category` is rewritten rather than
    `setdefault`-ed — an off-vocabulary value would otherwise be dropped."""
    issue = _issue()
    issue["category"] = "main_thread_blocking"
    work = [_make_work(0, call_path=["A"])]
    session.llm = FakeSpindumpLLM(
        sa_responses=[_bundle_for(["A"])],
        sb_responses=[json.dumps([issue])],
        sc_responses=['{"valid": true}'],
    )

    received: List[Dict[str, Any]] = []

    async def _publish(_w: SpindumpWork, issues: List[Dict[str, Any]]) -> bool:
        received.extend(issues)
        return True

    pipeline = SpindumpPipeline(session, publish_callback=_publish)
    async with session:
        await pipeline.analyze_threads(work)

    assert received[0]["category"] == "concurrency"


def test_every_spindump_category_survives_the_level1_filter(tmp_path):
    """The normalizer's output vocabulary must be a subset of what the
    spindump run allow-lists, or normalization just moves the drop."""
    from hindsight.issue_filter.category_filter import CategoryBasedFilter

    allowed = CategoryBasedFilter(
        additional_allowed_categories=[
            "concurrency",
            "resourceManagement",
            "memoryManagement",
        ],
        dropped_issues_dir=str(tmp_path / "dropped"),
    ).get_allowed_categories()
    assert SPINDUMP_CATEGORIES <= allowed
    assert DEFAULT_SPINDUMP_CATEGORY in allowed
