"""Tests for function_contract_analyzer.py — selection, caching, retries, validation."""

import json
import re

import pytest

from hindsight.analyzers.data_flow.internal_flows.function_contract_analyzer import (
    FunctionContractAnalyzer,
    select_contract_functions,
)
from hindsight.analyzers.data_flow.internal_flows.models import FunctionFacts


class _FakeGraph:
    """Minimal stand-in for Phase 3's DataFlowGraph (duck-typed, per the interface doc)."""

    def __init__(self):
        self.functions = {}
        self._writers = {}
        self._readers = {}
        self._mutators = {}
        self._callers = {}
        self._callees = {}
        self._accesses = {}

    def writers_of(self, item_id):
        return self._writers.get(item_id, [])

    def readers_of(self, item_id):
        return self._readers.get(item_id, [])

    def mutators_of(self, item_id):
        return self._mutators.get(item_id, [])

    def callers_of(self, function):
        return self._callers.get(function, [])

    def callees_of(self, function):
        return self._callees.get(function, [])

    def accesses_by(self, function):
        return self._accesses.get(function, [])


class _FakeNavigation:
    def __init__(self, body: str = "int x = 0;"):
        self._body = body

    def get_tool_descriptions(self) -> str:
        return "(tools)"

    def execute_tool(self, tool_name, params) -> str:
        return "{}"

    def get_function_body(self, symbol_id: str) -> str:
        return json.dumps({"body": self._body})


class _FakeRateLimiter:
    async def acquire(self) -> None:
        return None


def _facts(file="Cart.m", body_hash="hash1") -> FunctionFacts:
    return FunctionFacts(
        function="Cart::addItem:",
        owning_class="Cart",
        file=file,
        start_line=1,
        end_line=10,
        language="objc",
        body_hash=body_hash,
    )


def _valid_contract_response(function: str) -> str:
    contract = {
        "function": function,
        "parameters": [],
        "returns": {},
        "state_writes": [],
        "state_reads": [],
        "error_behavior": "none",
        "threading": "",
        "side_effects": [],
    }
    return "```json\n" + json.dumps({"contract": contract}) + "\n```"


def _function_from_prompt(messages) -> str:
    match = re.search(r"`([^`]+)`", messages[0]["content"])
    assert match is not None
    return match.group(1)


def _analyzer(graph, navigation, llm, cache_path, retry_backoff=0, max_workers=2):
    return FunctionContractAnalyzer(
        navigation=navigation,
        data_flow_graph=graph,
        llm_request_fn=llm,
        rate_limiter=_FakeRateLimiter(),
        max_workers=max_workers,
        max_tool_iterations=5,
        cache_path=cache_path,
        prompts_dir=None,
        retry_backoff_seconds=retry_backoff,
    )


# --- select_contract_functions ---------------------------------------------------------


def test_select_contract_functions_primary_then_secondary_capped():
    graph = _FakeGraph()
    graph._writers["prop:Cart.total"] = ["B"]
    graph._readers["prop:Cart.total"] = ["A"]
    graph._callers["A"] = ["X"]
    graph._callees["B"] = ["Y"]

    selected = select_contract_functions(graph, ["prop:Cart.total"], max_functions=10)
    assert selected == ["A", "B", "X", "Y"]

    capped = select_contract_functions(graph, ["prop:Cart.total"], max_functions=1)
    assert capped == ["A"]


def test_select_contract_functions_is_deterministic_regardless_of_item_order():
    graph = _FakeGraph()
    graph._writers["prop:A"] = ["Writer"]
    graph._readers["prop:B"] = ["Reader"]

    forward = select_contract_functions(graph, ["prop:A", "prop:B"], max_functions=10)
    backward = select_contract_functions(graph, ["prop:B", "prop:A"], max_functions=10)
    assert forward == backward == ["Reader", "Writer"]


# --- FunctionContractAnalyzer: caching ---------------------------------------------------


@pytest.mark.asyncio
async def test_analyze_all_returns_valid_contract_and_caches(tmp_path):
    graph = _FakeGraph()
    graph.functions["Cart::addItem:"] = _facts()
    cache_path = str(tmp_path / "contract_cache.json")

    calls = []

    async def llm(system_prompt, messages):
        calls.append(_function_from_prompt(messages))
        return _valid_contract_response("Cart::addItem:")

    analyzer = _analyzer(graph, _FakeNavigation(), llm, cache_path)
    contracts = await analyzer.analyze_all(["Cart::addItem:"])

    assert contracts["Cart::addItem:"]["error_behavior"] == "none"
    assert analyzer.failed_functions == []
    assert calls == ["Cart::addItem:"]

    # A second analyzer sharing the cache file, same body hash: no LLM call.
    calls2 = []

    async def llm2(system_prompt, messages):
        calls2.append(_function_from_prompt(messages))
        return _valid_contract_response("Cart::addItem:")

    analyzer2 = _analyzer(graph, _FakeNavigation(), llm2, cache_path)
    contracts2 = await analyzer2.analyze_all(["Cart::addItem:"])

    assert contracts2["Cart::addItem:"]["function"] == "Cart::addItem:"
    assert calls2 == []


@pytest.mark.asyncio
async def test_cache_miss_when_body_hash_changes(tmp_path):
    graph = _FakeGraph()
    graph.functions["Cart::addItem:"] = _facts(body_hash="hash1")
    cache_path = str(tmp_path / "contract_cache.json")

    async def llm(system_prompt, messages):
        return _valid_contract_response("Cart::addItem:")

    first = _analyzer(graph, _FakeNavigation(), llm, cache_path)
    await first.analyze_all(["Cart::addItem:"])

    graph.functions["Cart::addItem:"] = _facts(body_hash="hash2")
    calls = []

    async def llm2(system_prompt, messages):
        calls.append(_function_from_prompt(messages))
        return _valid_contract_response("Cart::addItem:")

    second = _analyzer(graph, _FakeNavigation(), llm2, cache_path)
    await second.analyze_all(["Cart::addItem:"])

    assert calls == ["Cart::addItem:"]  # re-analyzed because the body hash changed


@pytest.mark.asyncio
async def test_cache_key_without_facts_uses_navigation_body_hash(tmp_path):
    graph = _FakeGraph()  # no Phase 2 facts for "Free::fn"
    cache_path = str(tmp_path / "contract_cache.json")

    async def llm(system_prompt, messages):
        return _valid_contract_response("Free::fn")

    analyzer = _analyzer(graph, _FakeNavigation(body="same body"), llm, cache_path)
    await analyzer.analyze_all(["Free::fn"])

    with open(cache_path) as f:
        cache = json.load(f)
    assert any(key.startswith("Free::fn#") for key in cache)


# --- FunctionContractAnalyzer: retry and validation ---------------------------------------


@pytest.mark.asyncio
async def test_retry_round_recovers_a_failed_function(tmp_path):
    graph = _FakeGraph()
    graph.functions["Cart::addItem:"] = _facts()
    cache_path = str(tmp_path / "contract_cache.json")

    attempt = {"n": 0}

    async def flaky_llm(system_prompt, messages):
        attempt["n"] += 1
        if attempt["n"] == 1:
            return ""  # empty response -> conversation fails
        return _valid_contract_response("Cart::addItem:")

    analyzer = _analyzer(graph, _FakeNavigation(), flaky_llm, cache_path, retry_backoff=0)
    contracts = await analyzer.analyze_all(["Cart::addItem:"])

    assert attempt["n"] == 2
    assert "Cart::addItem:" in contracts
    assert analyzer.failed_functions == []


@pytest.mark.asyncio
async def test_invalid_contract_after_retry_is_reported_as_failed(tmp_path):
    graph = _FakeGraph()
    graph.functions["Cart::addItem:"] = _facts()
    cache_path = str(tmp_path / "contract_cache.json")

    async def bad_llm(system_prompt, messages):
        # Missing required fields (e.g. error_behavior) -> always invalid.
        return "```json\n" + json.dumps({"contract": {"function": "Cart::addItem:"}}) + "\n```"

    analyzer = _analyzer(graph, _FakeNavigation(), bad_llm, cache_path, retry_backoff=0)
    contracts = await analyzer.analyze_all(["Cart::addItem:"])

    assert "Cart::addItem:" not in contracts
    assert analyzer.failed_functions == ["Cart::addItem:"]
