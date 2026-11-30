"""Tests for data_item_prioritizer.py — Phase 5 scoring, capping, and include patterns."""

from hindsight.analyzers.data_flow.internal_flows.data_item_prioritizer import prioritize_data_items
from hindsight.analyzers.data_flow.internal_flows.models import (
    ITEM_DEFAULTS,
    ITEM_PROPERTY,
    DataItem,
    FunctionFacts,
)


class FakeGraph:
    """Minimal stand-in for `DataFlowGraph`: only the attributes/methods Phase 5 reads."""

    def __init__(self, items, functions=None, pairs=None):
        self.items = {item.item_id: item for item in items}
        self.functions = functions or {}
        self.pairs = pairs or []

    def pairs_for_item(self, item_id):
        return [pair for pair in self.pairs if item_id in pair.data_items]


def _facts(function, owning_class="Cart", **kwargs):
    return FunctionFacts(
        function=function,
        owning_class=owning_class,
        file="Cart.m",
        start_line=1,
        end_line=5,
        language="objc",
        body_hash="h",
        **kwargs,
    )


def test_persisted_item_with_more_signals_outranks_a_plain_property():
    persisted = DataItem(
        item_id="defaults:token",
        item_type=ITEM_DEFAULTS,
        owning_class="",
        writers=["Session::save"],
        readers=["Session::load"],
    )
    plain = DataItem(
        item_id="prop:Cart.total",
        item_type=ITEM_PROPERTY,
        owning_class="Cart",
        writers=["Cart::addItem:"],
        readers=["Cart::total"],
    )
    graph = FakeGraph([persisted, plain])

    selected, skipped = prioritize_data_items(graph, max_items=10, include_patterns=[])

    assert [item["item_id"] for item in selected] == ["defaults:token", "prop:Cart.total"]
    assert skipped == {}


def test_single_function_private_item_scores_below_a_shared_ui_backed_item():
    private_item = DataItem(
        item_id="prop:Cart._cache",
        item_type=ITEM_PROPERTY,
        owning_class="Cart",
        writers=["Cart::refresh"],
        readers=["Cart::refresh"],
    )
    shared_item = DataItem(
        item_id="prop:Cart.total",
        item_type=ITEM_PROPERTY,
        owning_class="Cart",
        writers=["Cart::addItem:"],
        readers=["CartView::render"],
    )
    graph = FakeGraph(
        [private_item, shared_item],
        functions={"CartView::render": _facts("CartView::render", owning_class="CartView", is_ui=True)},
    )

    selected, _ = prioritize_data_items(graph, max_items=10, include_patterns=[])

    assert [item["item_id"] for item in selected] == ["prop:Cart.total", "prop:Cart._cache"]
    assert selected[1]["score"] < 0
    assert any("same function" in reason for reason in selected[1]["reasons"])


def test_cap_keeps_the_highest_scores_and_counts_the_rest_as_skipped():
    items = [
        DataItem(
            item_id=f"prop:Cart.v{i}",
            item_type=ITEM_PROPERTY,
            owning_class="Cart",
            writers=[f"Cart::w{i}"],
            readers=[f"Cart::r{i}"],
        )
        for i in range(5)
    ]
    # Give item 0 extra signals (a second writer in another class) so its score is unambiguously highest.
    items[0].writers = ["Cart::w0", "Other::w0"]
    graph = FakeGraph(items)

    selected, skipped = prioritize_data_items(graph, max_items=2, include_patterns=[])

    assert [item["item_id"] for item in selected] == ["prop:Cart.v0", "prop:Cart.v1"]
    assert skipped == {"prop": 3}


def test_include_patterns_add_matching_items_on_top_of_the_cap():
    items = [
        DataItem(
            item_id=f"defaults:k{i}",
            item_type=ITEM_DEFAULTS,
            owning_class="",
            writers=[f"Store::w{i}"],
            readers=[f"Store::r{i}"],
        )
        for i in range(5)
    ]
    graph = FakeGraph(items)

    selected, skipped = prioritize_data_items(graph, max_items=2, include_patterns=["defaults:k4"])

    selected_ids = [item["item_id"] for item in selected]
    # Top 2 by score/id tie-break, plus the forced item; it does not bump v1 out of the cap.
    assert selected_ids == ["defaults:k0", "defaults:k1", "defaults:k4"]
    assert skipped == {"defaults": 2}
    forced = next(item for item in selected if item["item_id"] == "defaults:k4")
    assert any("include_items" in reason for reason in forced["reasons"])


def test_include_pattern_matching_an_already_selected_item_does_not_duplicate_it():
    items = [
        DataItem(
            item_id="defaults:only",
            item_type=ITEM_DEFAULTS,
            owning_class="",
            writers=["Store::write"],
            readers=["Store::read"],
        )
    ]
    graph = FakeGraph(items)

    selected, skipped = prioritize_data_items(graph, max_items=10, include_patterns=["defaults:*"])

    assert [item["item_id"] for item in selected] == ["defaults:only"]
    assert skipped == {}
