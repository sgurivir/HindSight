"""
Tests for work_units.py — pair/data-item/hop construction, hints, contract hash, cap and order.
"""

from hindsight.analyzers.data_flow.internal_flows.work_units import (
    UNIT_DATA_ITEM,
    UNIT_HOP,
    UNIT_PAIR,
    build_work_units,
    contract_hash_of,
    plan_work_units,
    units_to_dicts,
    with_context,
)


class _FakePair:
    """Minimal stand-in for Phase 3's PairedOperation."""

    def __init__(self, kind, owning_class, first, second, data_items):
        self.kind = kind
        self.owning_class = owning_class
        self.first = first
        self.second = second
        self.data_items = data_items

    @property
    def key(self):
        return f"{self.kind}:{self.owning_class}:{'|'.join(sorted(self.first))}"

    def to_dict(self):
        return {
            "kind": self.kind,
            "owning_class": self.owning_class,
            "first": self.first,
            "second": self.second,
            "data_items": self.data_items,
            "key": self.key,
        }


class _FakeGraph:
    """Minimal stand-in for Phase 3's DataFlowGraph (duck-typed, per the interface doc)."""

    def __init__(self):
        self._writers = {}
        self._readers = {}
        self._mutators = {}
        self._callees = {}
        self._items_touched = {}
        self._paths = {}
        self._pairs_by_item = {}

    def writers_of(self, item_id):
        return self._writers.get(item_id, [])

    def readers_of(self, item_id):
        return self._readers.get(item_id, [])

    def mutators_of(self, item_id):
        return self._mutators.get(item_id, [])

    def callees_of(self, function):
        return self._callees.get(function, [])

    def items_touched_by(self, function):
        return self._items_touched.get(function, [])

    def paths_between(self, writer, reader):
        return self._paths.get((writer, reader), [])

    def pairs_for_item(self, item_id):
        return self._pairs_by_item.get(item_id, [])


# --- Data-item units -----------------------------------------------------------------------


def test_data_item_unit_includes_writers_readers_contracts_and_hints():
    graph = _FakeGraph()
    graph._writers["prop:Cart.total"] = ["Cart::setTotal:"]
    graph._readers["prop:Cart.total"] = ["Cart::display"]
    contracts = {
        "Cart::setTotal:": {"error_behavior": "none"},
        "Cart::display": {"error_behavior": "none"},
        "Other::fn": {"error_behavior": "none"},
    }
    candidates = [
        {"check": "nil_mismatch", "data_item": "prop:Cart.total", "summary": "s1"},
        {"check": "units_mismatch", "data_item": "prop:Other.x", "summary": "s2"},
    ]
    prioritized = [{"item_id": "prop:Cart.total", "score": 5.0}]

    units = build_work_units(graph, prioritized, contracts, candidates, max_units=10)

    item_units = [u for u in units if u.unit_type == UNIT_DATA_ITEM]
    assert len(item_units) == 1
    unit = item_units[0]
    assert unit.key == "data_item:prop:Cart.total"
    assert unit.functions == ["Cart::display", "Cart::setTotal:"]
    assert unit.contracts == {
        "Cart::setTotal:": {"error_behavior": "none"},
        "Cart::display": {"error_behavior": "none"},
    }
    assert unit.contract_hash == contract_hash_of(unit.contracts)
    assert len(unit.hints) == 1
    assert unit.hints[0]["check"] == "nil_mismatch"
    assert unit.hints[0]["unconfirmed"] is True


# --- Pair units ------------------------------------------------------------------------------


def test_pair_unit_dedup_and_priority_from_highest_scoring_item():
    graph = _FakeGraph()
    pair = _FakePair(
        "encode_decode", "Session",
        ["Session::encodeWithCoder:"], ["Session::initWithCoder:"],
        ["coding:Session.token"],
    )
    # The same pair is reachable from two different prioritized items.
    graph._pairs_by_item["prop:Session.token"] = [pair]
    graph._pairs_by_item["coding:Session.token"] = [pair]
    prioritized = [
        {"item_id": "prop:Session.token", "score": 1.0},
        {"item_id": "coding:Session.token", "score": 9.0},
    ]

    units = build_work_units(graph, prioritized, {}, [], max_units=10)

    pair_units = [u for u in units if u.unit_type == UNIT_PAIR]
    assert len(pair_units) == 1
    unit = pair_units[0]
    assert unit.priority == 9.0  # from the higher-scoring item, which is processed first
    assert unit.functions == ["Session::encodeWithCoder:", "Session::initWithCoder:"]
    assert unit.pair["kind"] == "encode_decode"


def test_pair_hints_matched_to_pair_data_items():
    graph = _FakeGraph()
    pair = _FakePair("save_load", "Store", ["Store::save"], ["Store::load"], ["defaults:store.key"])
    graph._pairs_by_item["defaults:store.key"] = [pair]
    candidates = [{"check": "pair_missing_partner", "data_item": "defaults:store.key", "summary": "s"}]
    prioritized = [{"item_id": "defaults:store.key", "score": 1.0}]

    units = build_work_units(graph, prioritized, {}, candidates, max_units=10)

    pair_unit = next(u for u in units if u.unit_type == UNIT_PAIR)
    assert len(pair_unit.hints) == 1
    assert pair_unit.hints[0]["unconfirmed"] is True


# --- Hop units -------------------------------------------------------------------------------


def test_hop_units_from_call_edges_and_write_read_edges():
    graph = _FakeGraph()
    graph._writers["item:x"] = ["Writer"]
    graph._readers["item:x"] = ["Reader"]
    graph._callees["Writer"] = ["Reader", "Outside"]  # "Outside" is not prioritized -> no hop
    graph._items_touched["Writer"] = ["item:x"]
    graph._items_touched["Reader"] = ["item:x"]
    graph._paths[("Writer", "Reader")] = [["Writer", "Reader"]]
    prioritized = [{"item_id": "item:x", "score": 3.0}]

    units = build_work_units(graph, prioritized, {}, [], max_units=10)

    hop_units = [u for u in units if u.unit_type == UNIT_HOP]
    keys = {u.key for u in hop_units}
    assert "hop:call:Writer->Reader" in keys
    assert "hop:write_read:item:x:Writer->Reader" in keys
    assert all("Outside" not in u.functions for u in hop_units)


def test_hop_write_read_requires_a_path():
    graph = _FakeGraph()
    graph._writers["item:x"] = ["Writer"]
    graph._readers["item:x"] = ["Reader"]
    # No path registered between Writer and Reader, and no call edge either.
    prioritized = [{"item_id": "item:x", "score": 3.0}]

    units = build_work_units(graph, prioritized, {}, [], max_units=10)

    assert [u for u in units if u.unit_type == UNIT_HOP] == []


# --- Ordering and cap -------------------------------------------------------------------------


def test_primary_units_precede_hop_units_and_are_priority_ordered():
    graph = _FakeGraph()
    graph._writers["item:low"] = ["W_low"]
    graph._readers["item:low"] = ["R_low"]
    graph._writers["item:high"] = ["W_high"]
    graph._readers["item:high"] = ["R_high"]
    graph._callees["W_high"] = ["R_high"]
    graph._items_touched["W_high"] = ["item:high"]
    graph._items_touched["R_high"] = ["item:high"]
    prioritized = [
        {"item_id": "item:low", "score": 1.0},
        {"item_id": "item:high", "score": 9.0},
    ]

    units = build_work_units(graph, prioritized, {}, [], max_units=10)

    types = [u.unit_type for u in units]
    assert types.index(UNIT_HOP) > types.index(UNIT_DATA_ITEM)
    item_units = [u for u in units if u.unit_type == UNIT_DATA_ITEM]
    assert [u.data_items[0] for u in item_units] == ["item:high", "item:low"]


def test_max_units_caps_total():
    graph = _FakeGraph()
    for i in range(5):
        item_id = f"item:{i}"
        graph._writers[item_id] = [f"W{i}"]
        graph._readers[item_id] = [f"R{i}"]
    prioritized = [{"item_id": f"item:{i}", "score": float(i)} for i in range(5)]

    units = build_work_units(graph, prioritized, {}, [], max_units=3)

    assert len(units) == 3


def _graph_with_many_primary_units_and_hops(item_count):
    """`item_count` data items plus one call edge (hop) per item."""
    graph = _FakeGraph()
    for i in range(item_count):
        item_id = f"item:{i}"
        graph._writers[item_id] = [f"W{i}"]
        graph._readers[item_id] = [f"R{i}"]
        graph._callees[f"W{i}"] = [f"R{i}"]
        graph._items_touched[f"W{i}"] = [item_id]
    prioritized = [{"item_id": f"item:{i}", "score": float(i)} for i in range(item_count)]
    return graph, prioritized


def test_budget_reserves_a_share_for_hop_units():
    graph, prioritized = _graph_with_many_primary_units_and_hops(10)

    plan = plan_work_units(graph, prioritized, {}, [], max_units=8, hop_share=0.25)

    types = [u.unit_type for u in plan.units]
    assert len(plan.units) == 8
    assert types.count(UNIT_HOP) == 2
    assert types.count(UNIT_DATA_ITEM) == 6
    # The highest-priority units of each kind are the ones kept.
    assert {u.priority for u in plan.units if u.unit_type == UNIT_HOP} == {9.0, 8.0}
    assert plan.skipped_by_type() == {UNIT_DATA_ITEM: 4, UNIT_HOP: 8}
    assert {u["key"] for u in plan.skipped_to_dicts()} == {u.key for u in plan.skipped}


def test_unused_hop_share_goes_to_primary_units():
    graph = _FakeGraph()
    for i in range(5):
        graph._writers[f"item:{i}"] = [f"W{i}"]
    prioritized = [{"item_id": f"item:{i}", "score": float(i)} for i in range(5)]

    plan = plan_work_units(graph, prioritized, {}, [], max_units=4, hop_share=0.5)

    assert len(plan.units) == 4
    assert plan.skipped_by_type() == {UNIT_DATA_ITEM: 1}


def test_selected_units_are_ordered_by_priority_across_kinds():
    graph, prioritized = _graph_with_many_primary_units_and_hops(4)

    units = build_work_units(graph, prioritized, {}, [], max_units=4, hop_share=0.5)

    assert [u.priority for u in units] == sorted((u.priority for u in units), reverse=True)
    # On a tie, the data-item unit comes before the hop unit.
    assert [u.unit_type for u in units[:2]] == [UNIT_DATA_ITEM, UNIT_HOP]


def test_nothing_skipped_within_budget():
    graph, prioritized = _graph_with_many_primary_units_and_hops(2)

    plan = plan_work_units(graph, prioritized, {}, [], max_units=10)

    assert len(plan.units) == 4
    assert plan.skipped == []


def test_no_budget_selects_every_unit_in_priority_order():
    graph, prioritized = _graph_with_many_primary_units_and_hops(10)

    plan = plan_work_units(graph, prioritized, {}, [], max_units=None, hop_share=0.25)

    assert len(plan.units) == 20
    assert plan.skipped == []
    assert [u.priority for u in plan.units] == sorted((u.priority for u in plan.units), reverse=True)


# --- Contract hash -----------------------------------------------------------------------------


def test_contract_hash_changes_when_a_contract_changes():
    graph = _FakeGraph()
    graph._writers["item:x"] = ["Writer"]
    prioritized = [{"item_id": "item:x", "score": 1.0}]

    units_a = build_work_units(graph, prioritized, {"Writer": {"error_behavior": "none"}}, [], max_units=10)
    units_b = build_work_units(graph, prioritized, {"Writer": {"error_behavior": "throws"}}, [], max_units=10)

    hash_a = next(u for u in units_a if u.unit_type == UNIT_DATA_ITEM).contract_hash
    hash_b = next(u for u in units_b if u.unit_type == UNIT_DATA_ITEM).contract_hash
    assert hash_a != hash_b


# --- Context attached after planning ---------------------------------------------------------


def test_with_context_matches_units_built_with_contracts_and_hints():
    graph = _FakeGraph()
    graph._writers["item:x"] = ["Writer"]
    graph._readers["item:x"] = ["Reader"]
    graph._callees["Writer"] = ["Reader"]
    graph._items_touched["Writer"] = ["item:x"]
    graph._items_touched["Reader"] = ["item:x"]
    graph._paths[("Writer", "Reader")] = [["Writer", "Reader"]]
    graph._pairs_by_item["item:x"] = [_FakePair("open_close", "C", ["Writer"], ["Reader"], ["item:x"])]
    prioritized = [{"item_id": "item:x", "score": 2.0}]
    contracts = {"Writer": {"error_behavior": "none"}, "Reader": {"error_behavior": "throws"}}
    candidates = [{"check": "nil_mismatch", "data_item": "item:x", "summary": "s"}]

    planned = build_work_units(graph, prioritized, {}, [], max_units=10)
    built = build_work_units(graph, prioritized, contracts, candidates, max_units=10)

    assert {u.unit_type for u in planned} == {UNIT_PAIR, UNIT_DATA_ITEM, UNIT_HOP}
    assert [with_context(u, contracts, candidates) for u in planned] == built


def test_units_to_dicts_leaves_out_contracts_and_hints():
    graph = _FakeGraph()
    graph._writers["item:x"] = ["Writer"]
    units = build_work_units(graph, [{"item_id": "item:x", "score": 1.0}], {"Writer": {}}, [], max_units=10)

    assert units_to_dicts(units) == [{
        "key": "data_item:item:x", "unit_type": UNIT_DATA_ITEM, "priority": 1.0,
        "data_items": ["item:x"], "functions": ["Writer"],
    }]
