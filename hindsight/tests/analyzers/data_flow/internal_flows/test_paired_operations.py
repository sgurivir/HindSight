"""Tests for paired_operations.py — Phase 3 pairing of operations that must mirror each other."""

from hindsight.analyzers.data_flow.internal_flows.models import (
    ITEM_CODING,
    ITEM_DEFAULTS,
    ITEM_PROPERTY,
    PAIR_ADD_REMOVE,
    PAIR_ENCODE_DECODE,
    PAIR_SAVE_LOAD,
    DataItem,
)
from hindsight.analyzers.data_flow.internal_flows.paired_operations import detect_paired_operations


def _item(item_id, item_type, owning_class="", writers=(), readers=(), mutators=()):
    return DataItem(
        item_id=item_id, item_type=item_type, owning_class=owning_class,
        writers=list(writers), readers=list(readers), mutators=list(mutators),
    )


def test_coding_item_pairs_writers_as_encoders_and_readers_as_decoders():
    items = {
        "coding:Session.token": _item(
            "coding:Session.token", ITEM_CODING, owning_class="Session",
            writers=["Session::encodeWithCoder:"], readers=["Session::initWithCoder:"],
        )
    }

    pairs = detect_paired_operations(items)

    encode_decode = [p for p in pairs if p.kind == PAIR_ENCODE_DECODE]
    assert len(encode_decode) == 1
    assert encode_decode[0].first == ["Session::encodeWithCoder:"]
    assert encode_decode[0].second == ["Session::initWithCoder:"]
    assert encode_decode[0].data_items == ["coding:Session.token"]


def test_persisted_item_pairs_as_save_load():
    items = {
        "defaults:cartTotal": _item(
            "defaults:cartTotal", ITEM_DEFAULTS, writers=["Cart::saveTotal"], readers=["Cart::loadTotal"],
        )
    }

    pairs = detect_paired_operations(items)

    save_load = [p for p in pairs if p.kind == PAIR_SAVE_LOAD]
    assert len(save_load) == 1
    assert save_load[0].first == ["Cart::saveTotal"]
    assert save_load[0].second == ["Cart::loadTotal"]


def test_missing_partner_produces_empty_second_half():
    items = {
        "coding:Session.token": _item(
            "coding:Session.token", ITEM_CODING, owning_class="Session", writers=["Session::encodeWithCoder:"],
        )
    }

    pairs = detect_paired_operations(items)

    encode_decode = [p for p in pairs if p.kind == PAIR_ENCODE_DECODE][0]
    assert encode_decode.first == ["Session::encodeWithCoder:"]
    assert encode_decode.second == []


def test_name_based_add_remove_pairs_by_suffix():
    items = {
        "prop:Cart.items": _item(
            "prop:Cart.items", ITEM_PROPERTY, owning_class="Cart",
            mutators=["Cart::addItem:", "Cart::removeItem:"],
        )
    }

    pairs = detect_paired_operations(items)

    add_remove = [p for p in pairs if p.kind == PAIR_ADD_REMOVE]
    assert len(add_remove) == 1
    assert add_remove[0].first == ["Cart::addItem:"]
    assert add_remove[0].second == ["Cart::removeItem:"]
    assert add_remove[0].data_items == ["prop:Cart.items"]


def test_name_based_pair_with_no_partner_still_appears():
    items = {
        "prop:Cart.items": _item("prop:Cart.items", ITEM_PROPERTY, owning_class="Cart", mutators=["Cart::addItem:"])
    }

    pairs = detect_paired_operations(items)

    add_remove = [p for p in pairs if p.kind == PAIR_ADD_REMOVE]
    assert len(add_remove) == 1
    assert add_remove[0].first == ["Cart::addItem:"]
    assert add_remove[0].second == []


def test_unrelated_item_types_produce_no_item_based_pairs():
    items = {"prop:Cart.total": _item("prop:Cart.total", ITEM_PROPERTY, owning_class="Cart", writers=["Cart::setTotal:"])}

    pairs = detect_paired_operations(items)

    assert all(p.kind not in (PAIR_ENCODE_DECODE, PAIR_SAVE_LOAD) for p in pairs)
