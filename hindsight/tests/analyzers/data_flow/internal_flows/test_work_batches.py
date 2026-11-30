"""
Tests for work_batches.py — batch split, units checked per batch under a budget,
and the contract functions a batch needs.
"""

from hindsight.analyzers.data_flow.internal_flows.work_batches import (
    contract_functions_for,
    select_units_to_check,
    split_into_batches,
)
from hindsight.analyzers.data_flow.internal_flows.work_units import UNIT_DATA_ITEM, WorkUnit


def _unit(key, functions=()):
    return WorkUnit(
        unit_type=UNIT_DATA_ITEM, key=key, data_items=[], functions=list(functions),
        contracts={}, contract_hash="", hints=[],
    )


def _keys(units):
    return [unit.key for unit in units]


def test_split_into_batches_keeps_order_and_size():
    units = [_unit(str(i)) for i in range(5)]

    batches = split_into_batches(units, 2)

    assert [_keys(batch) for batch in batches] == [["0", "1"], ["2", "3"], ["4"]]


def test_split_into_batches_uses_at_least_one_unit_per_batch():
    units = [_unit("a"), _unit("b")]

    assert [_keys(batch) for batch in split_into_batches(units, 0)] == [["a"], ["b"]]
    assert split_into_batches([], 3) == []


def test_select_without_limit_checks_every_unit():
    batch = [_unit("a"), _unit("b")]

    to_check, left = select_units_to_check(batch, set(), None)

    assert _keys(to_check) == ["a", "b"] and left == []


def test_select_keeps_earlier_units_and_limits_new_ones():
    batch = [_unit("new1"), _unit("old"), _unit("new2"), _unit("new3")]

    to_check, left = select_units_to_check(batch, {"old"}, 1)

    assert _keys(to_check) == ["new1", "old"]
    assert _keys(left) == ["new2", "new3"]


def test_select_with_no_budget_left_keeps_only_earlier_units():
    batch = [_unit("new"), _unit("old")]

    to_check, left = select_units_to_check(batch, {"old"}, 0)

    assert _keys(to_check) == ["old"] and _keys(left) == ["new"]


def test_contract_functions_for_follows_allowed_order_and_filters():
    units = [_unit("a", ["F3", "F1"]), _unit("b", ["F1", "Excluded"])]

    assert contract_functions_for(units, ["F1", "F2", "F3"]) == ["F1", "F3"]
