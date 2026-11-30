"""Tests for data_flow_graph.py — Phase 3 graph of calls, state accesses and pairs."""

from hindsight.analyzers.data_flow.internal_flows.data_flow_graph import DataFlowGraph
from hindsight.analyzers.data_flow.internal_flows.models import FunctionFacts, StateAccess, StateAccessIndex
from hindsight.core.lang_util.call_graph_util import CallGraph


def _facts(function, owning_class="Cart", **kwargs):
    kwargs.setdefault("is_initializer", False)
    kwargs.setdefault("dispatches_async", False)
    kwargs.setdefault("is_ui", False)
    return FunctionFacts(
        function=function, owning_class=owning_class, file="Cart.m",
        start_line=1, end_line=5, language="objc", body_hash="h", **kwargs,
    )


def _access(function, data_item, kind, flags=()):
    return StateAccess(function=function, data_item=data_item, kind=kind, file="Cart.m", line=1, snippet="x", flags=flags)


def _graph(accesses, functions=None, call_edges=()):
    call_graph = CallGraph()
    for caller, callee in call_edges:
        call_graph.add_edge(caller, callee)
    index = StateAccessIndex(accesses=list(accesses), functions=functions or {})
    return DataFlowGraph(call_graph, index)


def test_writers_readers_and_mutators_of_an_item():
    graph = _graph([
        _access("Cart::setTotal:", "prop:Cart.total", "write"),
        _access("Cart::addItem:", "prop:Cart.total", "mutate"),
        _access("Cart::displayTotal", "prop:Cart.total", "read"),
    ])

    assert graph.writers_of("prop:Cart.total") == ["Cart::setTotal:"]
    assert graph.mutators_of("prop:Cart.total") == ["Cart::addItem:"]
    assert graph.readers_of("prop:Cart.total") == ["Cart::displayTotal"]
    assert graph.writers_of("prop:Cart.missing") == []


def test_items_touched_by_and_accesses_by_function():
    accesses = [
        _access("Cart::addItem:", "prop:Cart.items", "mutate"),
        _access("Cart::addItem:", "prop:Cart.total", "mutate"),
    ]
    graph = _graph(accesses)

    assert graph.items_touched_by("Cart::addItem:") == ["prop:Cart.items", "prop:Cart.total"]
    assert graph.accesses_by("Cart::addItem:") == accesses
    assert graph.accesses_to("prop:Cart.items") == [accesses[0]]


def test_callers_and_callees_from_call_graph():
    graph = _graph([], call_edges=[("Cart::addItem:", "Cart::updateTotal"), ("Cart::save", "Cart::addItem:")])

    assert graph.callees_of("Cart::addItem:") == ["Cart::updateTotal"]
    assert graph.callers_of("Cart::addItem:") == ["Cart::save"]


def test_paths_between_finds_a_path_within_depth_cap():
    graph = _graph([], call_edges=[("A", "B"), ("B", "C"), ("C", "D")])

    assert graph.paths_between("A", "D", max_depth=3) == [["A", "B", "C", "D"]]
    assert graph.paths_between("A", "D", max_depth=2) == []


def test_paths_between_same_function_is_trivial_path():
    graph = _graph([])

    assert graph.paths_between("A", "A") == [["A"]]


def test_paths_between_avoids_cycles():
    graph = _graph([], call_edges=[("A", "B"), ("B", "A"), ("B", "C")])

    paths = graph.paths_between("A", "C", max_depth=5)

    assert paths == [["A", "B", "C"]]


def test_graph_to_dict_edge_types():
    accesses = [
        _access("Cart::setTotal:", "prop:Cart.total", "write"),
        _access("Cart::displayTotal", "prop:Cart.total", "read"),
        _access("Cart::addItem:", "prop:Cart.items", "mutate"),
        _access("Cart::save", "defaults:cartTotal", "write"),
        _access("Cart::load", "defaults:cartTotal", "read"),
        _access("Cart::notify", "notification:CartDidUpdate", "write"),
        _access("Cart::observe", "notification:CartDidUpdate", "read"),
    ]
    graph = _graph(accesses, call_edges=[("Cart::save", "Cart::setTotal:")])

    edges = graph.graph_to_dict()["edges"]
    edge_types = {(e["type"], e["from"], e["to"]) for e in edges}

    assert ("call", "Cart::save", "Cart::setTotal:") in edge_types
    assert ("write", "Cart::setTotal:", "prop:Cart.total") in edge_types
    assert ("read", "prop:Cart.total", "Cart::displayTotal") in edge_types
    assert ("mutate", "Cart::addItem:", "prop:Cart.items") in edge_types
    assert ("persist", "Cart::save", "defaults:cartTotal") in edge_types
    assert ("load", "defaults:cartTotal", "Cart::load") in edge_types
    assert ("post", "Cart::notify", "notification:CartDidUpdate") in edge_types
    assert ("observe", "notification:CartDidUpdate", "Cart::observe") in edge_types


def test_items_to_dict_includes_writer_and_reader_counts():
    graph = _graph([
        _access("Cart::setTotal:", "prop:Cart.total", "write"),
        _access("Cart::displayTotal", "prop:Cart.total", "read"),
    ])

    data = graph.items_to_dict()

    assert data["prop:Cart.total"]["writer_count"] == 1
    assert data["prop:Cart.total"]["reader_count"] == 1
    assert data["prop:Cart.total"]["owning_class"] == "Cart"


def test_pairs_for_item_returns_only_matching_pairs():
    graph = _graph([
        _access("Cart::save", "defaults:cartTotal", "write"),
        _access("Cart::load", "defaults:cartTotal", "read"),
    ])

    pairs = graph.pairs_for_item("defaults:cartTotal")

    assert len(pairs) == 1
    assert pairs[0].first == ["Cart::save"]
    assert graph.pairs_for_item("defaults:missing") == []


def test_functions_exposes_the_index_function_facts():
    facts = {"Cart::addItem:": _facts("Cart::addItem:", dispatches_async=True)}
    graph = _graph([], functions=facts)

    assert graph.functions["Cart::addItem:"].dispatches_async is True
