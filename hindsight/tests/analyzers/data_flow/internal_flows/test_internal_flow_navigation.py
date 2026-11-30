"""Tests for internal_flow_navigation.py — the Phase 4 CodeNavigationServer subclass."""

import json

from hindsight.analyzers.data_flow.internal_flows.internal_flow_navigation import (
    InternalFlowNavigationServer,
)
from hindsight.analyzers.data_flow.internal_flows.models import StateAccess
from hindsight.core.lang_util.call_graph_util import CallGraph
from hindsight.core.lang_util.code_navigation import CodeNavigationServer


class _FakeDataFlowGraph:
    """Minimal stand-in for Phase 3's DataFlowGraph (duck-typed, per the interface doc)."""

    def __init__(self):
        self.functions = {"Cart::addItem:": object(), "Cart::getTotal:": object()}
        self.items = {"prop:Cart.total": object()}
        self._accesses = {
            "Cart::addItem:": [
                StateAccess(
                    function="Cart::addItem:",
                    data_item="prop:Cart.total",
                    kind="write",
                    file="Cart.m",
                    line=10,
                    snippet="self.total = total;",
                )
            ]
        }
        self._writers = {"prop:Cart.total": ["Cart::addItem:"]}
        self._readers = {"prop:Cart.total": ["Cart::getTotal:"]}

    def accesses_by(self, function):
        return self._accesses.get(function, [])

    def writers_of(self, item_id):
        return self._writers.get(item_id, [])

    def readers_of(self, item_id):
        return self._readers.get(item_id, [])


def _server(contracts=None):
    graph = CallGraph()
    graph.add_edge("Cart::addItem:", "Cart::save:")
    return InternalFlowNavigationServer(
        repo_path="/repo",
        call_graph_data=[],
        call_graph=graph,
        data_flow_graph=_FakeDataFlowGraph(),
        contracts=contracts if contracts is not None else {},
    )


def test_get_state_accesses_returns_recorded_accesses():
    server = _server()

    result = json.loads(server.get_state_accesses("Cart::addItem:"))

    assert result["function"] == "Cart::addItem:"
    assert result["accesses"] == [
        {"data_item": "prop:Cart.total", "kind": "write", "line": 10, "snippet": "self.total = total;"}
    ]


def test_get_state_accesses_unknown_function_errors():
    server = _server()

    result = json.loads(server.get_state_accesses("Unknown::fn"))

    assert "error" in result


def test_get_item_writers_and_readers():
    server = _server()

    writers = json.loads(server.get_item_writers("prop:Cart.total"))
    readers = json.loads(server.get_item_readers("prop:Cart.total"))

    assert writers == {"item": "prop:Cart.total", "writers": ["Cart::addItem:"]}
    assert readers == {"item": "prop:Cart.total", "readers": ["Cart::getTotal:"]}


def test_get_item_writers_unknown_item_errors():
    server = _server()

    result = json.loads(server.get_item_writers("prop:Unknown.x"))

    assert "error" in result


def test_get_function_contract_reflects_live_dict():
    contracts = {}
    server = _server(contracts)

    assert "error" in json.loads(server.get_function_contract("Cart::addItem:"))

    contracts["Cart::addItem:"] = {"function": "Cart::addItem:", "error_behavior": "none"}

    result = json.loads(server.get_function_contract("Cart::addItem:"))
    assert result == {"function": "Cart::addItem:", "error_behavior": "none"}


def test_tool_descriptions_extend_base_text_unchanged():
    base_server = CodeNavigationServer("/repo", [])
    server = _server()

    base_text = base_server.get_tool_descriptions()
    extended_text = server.get_tool_descriptions()

    assert extended_text.startswith(base_text)
    for tool in ("get_state_accesses", "get_item_writers", "get_item_readers", "get_function_contract"):
        assert tool in extended_text


def test_execute_tool_dispatches_new_tools_and_falls_back_to_base():
    contracts = {"Cart::addItem:": {"function": "Cart::addItem:"}}
    server = _server(contracts)

    writers = json.loads(server.execute_tool("get_item_writers", {"item": "prop:Cart.total"}))
    assert writers["writers"] == ["Cart::addItem:"]

    contract = json.loads(server.execute_tool("get_function_contract", {"symbol_id": "Cart::addItem:"}))
    assert contract == {"function": "Cart::addItem:"}

    # Base tool still dispatches through the subclass.
    callers = json.loads(server.execute_tool("get_callers", {"symbol_id": "Cart::save:"}))
    assert callers["callers"] == ["Cart::addItem:"]

    unknown = json.loads(server.execute_tool("not_a_tool", {}))
    assert "error" in unknown
