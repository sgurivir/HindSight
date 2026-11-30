"""Tests for logic_finding_verifier.py — verification, thresholds, and caching."""

import json
import logging

import pytest

from hindsight.analyzers.data_flow.internal_flows.logic_finding_verifier import (
    LogicFindingVerifier,
    finalize_findings,
    finding_cache_key,
    partition_findings,
)


class _FakeNavigation:
    """Minimal stand-in for InternalFlowNavigationServer: no-op tools."""

    def get_tool_descriptions(self) -> str:
        return "(code tools)"

    def execute_tool(self, tool_name, params) -> str:
        return "{}"


class _NoLimiter:
    async def acquire(self) -> None:
        return None


def _finding(**overrides) -> dict:
    finding = {
        "category": "contract_mismatch",
        "data_item": "prop:Cart.total",
        "file": "Cart.m",
        "line": 42,
        "summary": "total not recomputed after item removal",
        "failure_scenario": "Remove the last item; total keeps its old value.",
        "evidence": [{"function": "Cart::removeItem:", "file": "Cart.m", "line": 40,
                       "role": "writer", "detail": "no recompute"}],
        "confidence": 0.8,
        "unit_key": "pair:Cart.total",
        "unit_type": "pair",
    }
    finding.update(overrides)
    return finding


def _answer(verdict: str, reason: str = "because", confidence=None) -> str:
    payload = {"verdict": verdict, "reason": reason}
    if confidence is not None:
        payload["confidence"] = confidence
    return "```json\n" + json.dumps(payload) + "\n```"


def _make_verifier(llm_fn, cache_path=None, prompts_dir=None, max_workers=2):
    return LogicFindingVerifier(
        navigation=_FakeNavigation(),
        llm_request_fn=llm_fn,
        rate_limiter=_NoLimiter(),
        max_workers=max_workers,
        max_tool_iterations=5,
        cache_path=cache_path,
        prompts_dir=prompts_dir,
    )


@pytest.mark.asyncio
async def test_confirmed_and_refuted_verdicts_are_attached(tmp_path):
    async def llm(system_prompt, messages):
        if "Cart.items" in messages[0]["content"]:
            return _answer("refuted", "a guard clause protects this")
        return _answer("confirmed", "traced through real code")

    verifier = _make_verifier(llm, str(tmp_path / "cache.json"))
    findings = [_finding(), _finding(data_item="prop:Cart.items")]

    verified = await verifier.verify_all(findings)

    assert verified[0]["verdict"] == "confirmed"
    assert verified[1]["verdict"] == "refuted"
    assert verified[1]["verification_reason"] == "a guard clause protects this"
    assert verifier.failed_keys == []


@pytest.mark.asyncio
async def test_finalize_drops_refuted_and_below_min_confidence():
    verified = [
        {**_finding(), "verdict": "refuted", "confidence": 0.9},
        {**_finding(file="Low.m"), "verdict": "confirmed", "confidence": 0.1},
        {**_finding(file="Kept.m"), "verdict": "confirmed", "confidence": 0.5},
    ]

    issues = finalize_findings(verified, min_report_confidence=0.4, confirmed_confidence=0.7)

    assert len(issues) == 1
    assert issues[0]["file"] == "Kept.m"
    assert issues[0]["needs_review"] is True  # below confirmed_confidence


def test_finalize_marks_high_confidence_confirmed_as_not_needing_review():
    verified = [{**_finding(), "verdict": "confirmed", "confidence": 0.9}]

    issues = finalize_findings(verified, min_report_confidence=0.4, confirmed_confidence=0.7)

    assert issues[0]["needs_review"] is False


def test_finalize_keeps_unverified_findings_flagged_for_review():
    verified = [{**_finding(), "verdict": "unverified", "confidence": 0.9}]

    issues = finalize_findings(verified, min_report_confidence=0.4, confirmed_confidence=0.7)

    assert len(issues) == 1
    assert issues[0]["needs_review"] is True


def test_finalize_keeps_low_confidence_unverified_findings_for_review():
    verified = [{**_finding(), "verdict": "unverified", "confidence": 0.1}]

    issues = finalize_findings(verified, min_report_confidence=0.4, confirmed_confidence=0.7)

    assert len(issues) == 1
    assert issues[0]["needs_review"] is True


def test_partition_returns_filtered_findings_with_reasons():
    verified = [
        {**_finding(file="Refuted.m"), "verdict": "refuted", "confidence": 0.9},
        {**_finding(file="Low.m"), "verdict": "confirmed", "confidence": 0.1},
        {**_finding(file="Kept.m"), "verdict": "confirmed", "confidence": 0.9},
    ]

    issues, filtered = partition_findings(verified, min_report_confidence=0.4, confirmed_confidence=0.7)

    assert [i["file"] for i in issues] == ["Kept.m"]
    assert {(f["file"], f["filter_reason"]) for f in filtered} == {
        ("Refuted.m", "refuted"),
        ("Low.m", "below_min_confidence"),
    }


@pytest.mark.asyncio
async def test_failed_verification_kept_unverified_and_not_cached(tmp_path):
    cache_path = tmp_path / "cache.json"

    async def failing_llm(system_prompt, messages):
        return "I cannot decide."

    verifier = _make_verifier(failing_llm, str(cache_path))
    verified = await verifier.verify_all([_finding()])

    assert verified[0]["verdict"] == "unverified"
    assert verifier.failed_keys == [finding_cache_key(_finding())]
    assert not cache_path.exists()


@pytest.mark.asyncio
async def test_cache_hit_skips_the_llm(tmp_path):
    cache_path = tmp_path / "cache.json"
    finding = _finding()
    cache_path.write_text(json.dumps({
        finding_cache_key(finding): {"verdict": "confirmed", "verification_reason": "cached"},
    }))

    calls = []

    async def llm(system_prompt, messages):
        calls.append(messages)
        return _answer("refuted")

    verifier = _make_verifier(llm, str(cache_path))
    verified = await verifier.verify_all([finding])

    assert calls == []
    assert verified[0]["verdict"] == "confirmed"
    assert verified[0]["verification_reason"] == "cached"


@pytest.mark.asyncio
async def test_successful_verification_is_persisted_to_cache(tmp_path):
    cache_path = tmp_path / "cache.json"
    finding = _finding()

    async def llm(system_prompt, messages):
        return _answer("confirmed", "seen it", confidence=0.95)

    verifier = _make_verifier(llm, str(cache_path))
    verified = await verifier.verify_all([finding])

    assert verified[0]["confidence"] == 0.95
    with open(cache_path) as f:
        cached = json.load(f)
    assert cached[finding_cache_key(finding)]["verdict"] == "confirmed"


@pytest.mark.asyncio
async def test_non_numeric_revised_confidence_warns_and_keeps_the_prior_confidence(caplog):
    async def llm(system_prompt, messages):
        return _answer("confirmed", "seen it", confidence="very high")

    finding = _finding(confidence=0.6)
    with caplog.at_level(logging.WARNING):
        verified = await _make_verifier(llm).verify_all([finding])

    assert verified[0]["confidence"] == 0.6  # unchanged: the bad value was rejected, not coerced
    assert any("non-numeric confidence" in r.message for r in caplog.records)


_STEPS = [{"step": "Remove the last item.", "file": "Cart.m", "start_line": 40, "end_line": 41, "function": "Cart::removeItem:"}]


def _answer_with_steps(verdict: str, steps) -> str:
    return "```json\n" + json.dumps({"verdict": verdict, "reason": "r", "reproduction_steps": steps}) + "\n```"


@pytest.mark.asyncio
async def test_user_prompt_shows_steps_and_confirmed_verdict_corrects_them(tmp_path):
    prompts = []
    corrected = [{"step": "Call removeItem: on a one-item cart.", "file": "Cart.m", "start_line": 39, "end_line": 41}]

    async def llm(system_prompt, messages):
        prompts.append(messages[0]["content"])
        return _answer_with_steps("confirmed", corrected)

    verified = await _make_verifier(llm).verify_all([_finding(reproduction_steps=_STEPS)])

    assert "1. Remove the last item. (`Cart::removeItem:` Cart.m:40-41)" in prompts[0]
    assert verified[0]["reproduction_steps"][0]["step"] == "Call removeItem: on a one-item cart."
    assert verified[0]["reproduction_steps"][0]["start_line"] == 39


@pytest.mark.asyncio
async def test_steps_are_kept_when_the_verifier_gives_none_or_refutes():
    async def confirm(system_prompt, messages):
        return _answer("confirmed")

    async def refute(system_prompt, messages):
        return _answer_with_steps("refuted", [{"step": "ignored"}])

    kept = await _make_verifier(confirm).verify_all([_finding(reproduction_steps=_STEPS)])
    refuted = await _make_verifier(refute).verify_all([_finding(reproduction_steps=_STEPS)])

    assert kept[0]["reproduction_steps"] == _STEPS
    assert refuted[0]["reproduction_steps"] == _STEPS


# --- Phase 6.1: prior-knowledge injection --------------------------------------------------------


def _verifier_with_knowledge(llm, knowledge, max_workers=2):
    return LogicFindingVerifier(
        navigation=_FakeNavigation(),
        llm_request_fn=llm,
        rate_limiter=_NoLimiter(),
        max_workers=max_workers,
        max_tool_iterations=5,
        cache_path=None,
        knowledge=knowledge,
    )


@pytest.mark.asyncio
async def test_prior_knowledge_block_appears_for_evidence_functions(tmp_path):
    from hindsight.analyzers.data_flow.knowledge_toolset import KnowledgeToolset
    from hindsight.core.knowledge import KnowledgeStore

    store = KnowledgeStore(db_path=str(tmp_path / "k.db"), repo_name="demo")
    store.record_learning(
        subject="code", kind="summary", entity_key="Cart.m::Cart::removeItem:",
        summary="never recomputes the cached total", confidence=0.9, function_name="Cart::removeItem:",
    )
    seen_prompts = []

    async def llm(system_prompt, messages):
        seen_prompts.append(messages[0]["content"])
        return _answer("confirmed")

    verifier = _verifier_with_knowledge(llm, KnowledgeToolset(store))
    await verifier.verify_all([_finding()])

    assert "Prior knowledge from previous analyses" in seen_prompts[0]
    assert "never recomputes the cached total" in seen_prompts[0]
    store.close()


@pytest.mark.asyncio
async def test_prior_knowledge_block_absent_without_a_knowledge_toolset():
    seen_prompts = []

    async def llm(system_prompt, messages):
        seen_prompts.append(messages[0]["content"])
        return _answer("confirmed")

    verifier = _make_verifier(llm)
    await verifier.verify_all([_finding()])

    assert "Prior knowledge from previous analyses" not in seen_prompts[0]
