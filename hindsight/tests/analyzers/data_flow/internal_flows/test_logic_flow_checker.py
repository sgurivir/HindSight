"""
Tests for logic_flow_checker.py — prompt building per unit type, dropping findings
without a concrete failure_scenario or with an unknown category, caching, and
unit annotation.
"""

import json
import logging

import pytest

from hindsight.analyzers.data_flow.internal_flows.logic_flow_checker import LogicFlowChecker
from hindsight.analyzers.data_flow.internal_flows.work_units import WorkUnit, contract_hash_of


class _FakeCatalog:
    TOOL_NAMES = {"list_logic_bug_categories"}
    category_ids = ["contract_mismatch", "lost_data"]

    def get_tool_descriptions(self):
        return "(catalog tools)"

    def execute_tool(self, tool_name, params):
        return json.dumps({"tool": tool_name})


class _FakeNavigation:
    def get_tool_descriptions(self):
        return "(code tools)"

    def execute_tool(self, tool_name, params):
        return json.dumps({"tool": tool_name})


class _FakeRateLimiter:
    async def acquire(self):
        return None


def _answer(*findings) -> str:
    return "```json\n" + json.dumps({"findings": list(findings)}) + "\n```"


def _finding(category="contract_mismatch", scenario="Given X, Y happens instead of Z.") -> dict:
    return {
        "category": category,
        "data_item": "prop:Cart.total",
        "file": "Cart.m",
        "line": 10,
        "summary": "Mismatch",
        "failure_scenario": scenario,
        "evidence": [],
        "confidence": 0.8,
    }


def _pair_unit(key="pair:encode_decode:Session", priority=1.0, contracts=None) -> WorkUnit:
    contracts = contracts or {}
    return WorkUnit(
        unit_type="pair", key=key, data_items=["coding:Session.token"],
        functions=["Session::encodeWithCoder:", "Session::initWithCoder:"],
        contracts=contracts, contract_hash=contract_hash_of(contracts), hints=[],
        pair={"kind": "encode_decode", "owning_class": "Session",
              "first": ["Session::encodeWithCoder:"], "second": ["Session::initWithCoder:"],
              "data_items": ["coding:Session.token"], "key": "encode_decode:Session:Session::encodeWithCoder:"},
        priority=priority,
    )


def _item_unit(item_id="prop:Cart.total", priority=1.0, contracts=None, hints=None) -> WorkUnit:
    contracts = contracts or {}
    return WorkUnit(
        unit_type="data_item", key=f"data_item:{item_id}", data_items=[item_id],
        functions=["Cart::setTotal:", "Cart::display"], contracts=contracts,
        contract_hash=contract_hash_of(contracts), hints=hints or [], priority=priority,
    )


def _hop_unit(functions=("Writer", "Reader"), priority=1.0, contracts=None) -> WorkUnit:
    contracts = contracts or {}
    return WorkUnit(
        unit_type="hop", key=f"hop:call:{functions[0]}->{functions[1]}", data_items=["item:x"],
        functions=list(functions), contracts=contracts, contract_hash=contract_hash_of(contracts),
        hints=[], priority=priority,
    )


def _checker(llm, cache_path=None, prompts_dir=None, catalog=None):
    return LogicFlowChecker(
        navigation=_FakeNavigation(),
        catalog=catalog or _FakeCatalog(),
        llm_request_fn=llm,
        rate_limiter=_FakeRateLimiter(),
        max_workers=2,
        max_tool_iterations=5,
        cache_path=cache_path,
        prompts_dir=prompts_dir,
    )


# --- Prompt building per unit type ------------------------------------------------------------


@pytest.mark.asyncio
async def test_pair_unit_builds_pair_prompt_with_both_sides():
    seen_prompts = []

    async def llm(system_prompt, messages):
        seen_prompts.append(messages[0]["content"])
        return _answer()

    checker = _checker(llm)
    await checker.check_all([_pair_unit()])

    prompt = seen_prompts[0]
    assert "Session::encodeWithCoder:" in prompt
    assert "Session::initWithCoder:" in prompt
    assert "encode_decode" in prompt


@pytest.mark.asyncio
async def test_data_item_unit_builds_item_prompt_with_data_item_and_functions():
    seen_prompts = []

    async def llm(system_prompt, messages):
        seen_prompts.append(messages[0]["content"])
        return _answer()

    checker = _checker(llm)
    await checker.check_all([_item_unit()])

    prompt = seen_prompts[0]
    assert "prop:Cart.total" in prompt
    assert "Cart::setTotal:" in prompt
    assert "Cart::display" in prompt


@pytest.mark.asyncio
async def test_hop_unit_builds_hop_prompt_with_both_functions():
    seen_prompts = []

    async def llm(system_prompt, messages):
        seen_prompts.append(messages[0]["content"])
        return _answer()

    checker = _checker(llm)
    await checker.check_all([_hop_unit()])

    prompt = seen_prompts[0]
    assert "Writer" in prompt
    assert "Reader" in prompt


@pytest.mark.asyncio
async def test_system_prompt_includes_catalog_and_code_tools_and_category_ids():
    seen_system_prompts = []

    async def llm(system_prompt, messages):
        seen_system_prompts.append(system_prompt)
        return _answer()

    checker = _checker(llm)
    await checker.check_all([_item_unit()])

    system_prompt = seen_system_prompts[0]
    assert "(catalog tools)" in system_prompt
    assert "(code tools)" in system_prompt
    assert "contract_mismatch" in system_prompt and "lost_data" in system_prompt


# --- Dropping findings -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_findings_without_failure_scenario_are_dropped():
    async def llm(system_prompt, messages):
        return _answer(_finding(scenario=""), _finding(scenario="   "))

    checker = _checker(llm)
    findings = await checker.check_all([_item_unit()])

    assert findings == []


@pytest.mark.asyncio
async def test_findings_without_failure_scenario_are_dropped_with_a_logged_reason(caplog):
    async def llm(system_prompt, messages):
        return _answer(_finding(scenario=""))

    checker = _checker(llm)
    with caplog.at_level(logging.WARNING):
        await checker.check_all([_item_unit()])

    assert any("no concrete failure_scenario" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_findings_with_unknown_category_are_dropped():
    async def llm(system_prompt, messages):
        return _answer(_finding(category="not_a_real_category"))

    checker = _checker(llm)
    findings = await checker.check_all([_item_unit()])

    assert findings == []


@pytest.mark.asyncio
async def test_findings_with_unknown_category_are_dropped_with_a_logged_reason(caplog):
    async def llm(system_prompt, messages):
        return _answer(_finding(category="not_a_real_category"))

    checker = _checker(llm)
    with caplog.at_level(logging.WARNING):
        await checker.check_all([_item_unit()])

    assert any("unknown category" in r.message and "not_a_real_category" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_valid_finding_is_kept_and_annotated_with_unit_info():
    async def llm(system_prompt, messages):
        return _answer(_finding())

    unit = _item_unit(item_id="prop:Cart.total")
    checker = _checker(llm)
    findings = await checker.check_all([unit])

    assert len(findings) == 1
    assert findings[0]["unit_key"] == unit.key
    assert findings[0]["unit_type"] == "data_item"
    assert findings[0]["category"] == "contract_mismatch"


# --- Caching -------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cache_key_changes_when_contract_changes(tmp_path):
    cache_path = str(tmp_path / "logic_check_cache.json")
    calls = []

    async def llm(system_prompt, messages):
        calls.append(messages[0]["content"])
        return _answer(_finding())

    unit_a = _item_unit(contracts={"Cart::setTotal:": {"error_behavior": "none"}})
    first = _checker(llm, cache_path=cache_path)
    await first.check_all([unit_a])
    assert len(calls) == 1

    # Same unit key, unchanged contract: second run skips the LLM call (cache hit).
    second = _checker(llm, cache_path=cache_path)
    findings = await second.check_all([unit_a])
    assert len(calls) == 1
    assert len(findings) == 1

    # Same unit key, changed contract: cache key differs, so the LLM runs again.
    unit_b = _item_unit(contracts={"Cart::setTotal:": {"error_behavior": "throws"}})
    assert unit_b.contract_hash != unit_a.contract_hash
    third = _checker(llm, cache_path=cache_path)
    await third.check_all([unit_b])
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_failed_units_are_not_cached_and_are_retried(tmp_path):
    cache_path = str(tmp_path / "logic_check_cache.json")

    async def failing_llm(system_prompt, messages):
        return ""  # Empty response -> conversation fails.

    unit = _item_unit()
    first = _checker(failing_llm, cache_path=cache_path)
    findings = await first.check_all([unit])

    assert findings == []
    assert first.failed_unit_keys == [unit.key]
    assert not (tmp_path / "logic_check_cache.json").exists()

    calls = []

    async def working_llm(system_prompt, messages):
        calls.append(messages[0]["content"])
        return _answer(_finding())

    second = _checker(working_llm, cache_path=cache_path)
    findings = await second.check_all([unit])

    assert len(calls) == 1
    assert len(findings) == 1
    assert second.failed_unit_keys == []


@pytest.mark.asyncio
async def test_check_all_returns_findings_for_all_given_units_cached_and_new(tmp_path):
    cache_path = str(tmp_path / "logic_check_cache.json")
    unit_a = _item_unit(item_id="prop:A")
    unit_b = _item_unit(item_id="prop:B")

    async def llm(system_prompt, messages):
        return _answer(_finding())

    first = _checker(llm, cache_path=cache_path)
    await first.check_all([unit_a])

    calls = []

    async def llm2(system_prompt, messages):
        calls.append(messages[0]["content"])
        return _answer(_finding())

    second = _checker(llm2, cache_path=cache_path)
    findings = await second.check_all([unit_a, unit_b])

    # unit_a is cached (no LLM call); unit_b is new.
    assert len(calls) == 1
    assert len(findings) == 2


# --- Tool routing --------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_catalog_tool_calls_are_routed_to_the_catalog_not_navigation():
    class _TrackingCatalog(_FakeCatalog):
        def execute_tool(self, tool_name, params):
            calls.append(("catalog", tool_name))
            return json.dumps([])

    class _TrackingNavigation(_FakeNavigation):
        def execute_tool(self, tool_name, params):
            calls.append(("navigation", tool_name))
            return json.dumps({})

    calls = []
    turn = {"n": 0}

    async def llm(system_prompt, messages):
        turn["n"] += 1
        if turn["n"] == 1:
            return '```json\n{"tool": "list_logic_bug_categories"}\n```'
        return _answer()

    checker = LogicFlowChecker(
        navigation=_TrackingNavigation(), catalog=_TrackingCatalog(), llm_request_fn=llm,
        rate_limiter=_FakeRateLimiter(), max_workers=1, max_tool_iterations=5,
        cache_path=None, prompts_dir=None,
    )
    await checker.check_all([_item_unit()])

    assert calls == [("catalog", "list_logic_bug_categories")]


@pytest.mark.asyncio
async def test_reproduction_steps_are_normalized():
    async def llm(system_prompt, messages):
        return _answer({**_finding(), "reproduction_steps": [
            "Open an empty cart.", {"step": "display unwraps total.", "file": "Cart.m", "line": 60}, {"step": ""},
        ]})

    findings = await _checker(llm).check_all([_item_unit()])

    assert [(s["step"], s["start_line"]) for s in findings[0]["reproduction_steps"]] == [
        ("Open an empty cart.", None), ("display unwraps total.", 60),
    ]
    assert "reproduction_steps" in _checker(llm)._system_prompt()


@pytest.mark.asyncio
async def test_max_new_units_limits_llm_checks_and_keeps_cached_results(tmp_path):
    cache_path = tmp_path / "logic_check_cache.json"
    cached = _item_unit("prop:A")
    cache_path.write_text(json.dumps({
        f"{cached.key}#{cached.contract_hash}": [{**_finding(), "reproduction_steps": []}],
    }))
    checked = []

    async def llm(system_prompt, messages):
        checked.append(messages[0]["content"])
        return _answer()

    checker = _checker(llm, cache_path=str(cache_path))
    units = [cached, _item_unit("prop:B"), _item_unit("prop:C"), _item_unit("prop:D")]
    findings = await checker.check_all(units, max_new_units=2)

    assert len(checked) == 2 and "prop:B" in checked[0] + checked[1] and "prop:C" in checked[0] + checked[1]
    assert checker.skipped_unit_keys == ["data_item:prop:D"]
    assert len(findings) == 1  # the cached finding of prop:A
    assert checker.analyzed_unit_keys() == {"data_item:prop:A", "data_item:prop:B", "data_item:prop:C"}


@pytest.mark.asyncio
async def test_max_new_units_zero_checks_nothing():
    async def llm(system_prompt, messages):
        raise AssertionError("no LLM request expected")

    checker = _checker(llm)
    assert await checker.check_all([_item_unit()], max_new_units=0) == []
    assert checker.skipped_unit_keys == ["data_item:prop:Cart.total"]


@pytest.mark.asyncio
async def test_cached_findings_without_reproduction_steps_are_checked_again(tmp_path):
    cache_path = tmp_path / "logic_check_cache.json"
    unit = _item_unit()
    cache_path.write_text(json.dumps({f"{unit.key}#{unit.contract_hash}": [_finding()]}))
    checked = []

    async def llm(system_prompt, messages):
        checked.append(True)
        return _answer({**_finding(), "reproduction_steps": ["Open an empty cart."]})

    checker = _checker(llm, cache_path=str(cache_path))
    assert checker.analyzed_unit_keys() == set()
    findings = await checker.check_all([unit])

    assert checked == [True]
    assert findings[0]["reproduction_steps"][0]["step"] == "Open an empty cart."


# --- Phase 6.1: prior-knowledge injection --------------------------------------------------------


def _checker_with_knowledge(llm, knowledge):
    return LogicFlowChecker(
        navigation=_FakeNavigation(),
        catalog=_FakeCatalog(),
        llm_request_fn=llm,
        rate_limiter=_FakeRateLimiter(),
        max_workers=2,
        max_tool_iterations=5,
        cache_path=None,
        knowledge=knowledge,
    )


@pytest.mark.asyncio
async def test_prior_knowledge_block_appears_for_unit_functions(tmp_path):
    from hindsight.analyzers.data_flow.knowledge_toolset import KnowledgeToolset
    from hindsight.core.knowledge import KnowledgeStore

    store = KnowledgeStore(db_path=str(tmp_path / "k.db"), repo_name="demo")
    store.record_learning(
        subject="code", kind="summary", entity_key="Cart.m::Cart::setTotal:",
        summary="clamps total to zero or more", confidence=0.9, function_name="Cart::setTotal:",
    )
    seen_prompts = []

    async def llm(system_prompt, messages):
        seen_prompts.append(messages[0]["content"])
        return _answer()

    checker = _checker_with_knowledge(llm, KnowledgeToolset(store))
    await checker.check_all([_item_unit()])

    assert "Prior knowledge from previous analyses" in seen_prompts[0]
    assert "clamps total to zero or more" in seen_prompts[0]
    store.close()


@pytest.mark.asyncio
async def test_prior_knowledge_block_absent_without_a_knowledge_toolset():
    seen_prompts = []

    async def llm(system_prompt, messages):
        seen_prompts.append(messages[0]["content"])
        return _answer()

    checker = _checker(llm)
    await checker.check_all([_item_unit()])

    assert "Prior knowledge from previous analyses" not in seen_prompts[0]
