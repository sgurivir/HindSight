"""
Phase 2/3 fixture test: run state-access extraction and the data-flow graph
against `hindsight/tests/fixtures/internal_flows/` (see its README.md for the
seeded bugs) and check that every seeded property, key and notification
access is found, and that every seeded writer links to its readers.

This does not check bug *semantics* (nil mismatch, unit mismatch, ...); that
is Phase 6/7's job (deterministic pre-checks and LLM logic checks). This test
only covers what Phase 2 (state_access.py) and Phase 3 (data_flow_graph.py)
promise: the accesses exist and the graph connects writers to readers.
"""

import json
import os

import pytest

from hindsight.analyzers.data_flow.internal_flows.data_flow_graph import DataFlowGraph
from hindsight.analyzers.data_flow.internal_flows.state_access import extract_state_accesses
from hindsight.core.lang_util.call_graph_util import load_call_graph_from_json

FIXTURE_DIR = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "fixtures", "internal_flows"
)


@pytest.fixture(scope="module")
def graph():
    with open(os.path.join(FIXTURE_DIR, "merged_call_graph.json")) as f:
        call_graph_data = json.load(f)
    index = extract_state_accesses(call_graph_data, FIXTURE_DIR, lambda function, file_path: True)
    call_graph = load_call_graph_from_json(call_graph_data)
    return DataFlowGraph(call_graph, index)


# --- seeded property accesses are found ------------------------------------------------


def test_contract_mismatch_nil_write_and_force_unwrap_read(graph):
    item = "prop:Session.authToken"
    assert "Session::logout()" in graph.writers_of(item)
    assert "Session::sendRequest()" in graph.readers_of(item)
    writes = [a for a in graph.accesses_to(item) if a.function == "Session::logout()"]
    assert any("nil_value" in a.flags for a in writes)
    reads = [a for a in graph.accesses_to(item) if a.function == "Session::sendRequest()"]
    assert any("force_unwrap" in a.flags for a in reads)


def test_lossy_conversion_writer_and_reader_of_duration(graph):
    item = "prop:Session.durationSeconds"
    assert "Session::setDurationFromServer(ms:)" in graph.writers_of(item)
    assert "Session::setDurationFromServerCorrectly(ms:)" in graph.writers_of(item)
    assert "Session::minutesElapsed()" in graph.readers_of(item)


def test_inconsistent_handling_writer_and_reader_of_email(graph):
    item = "prop:Session.email"
    assert "Session::setEmailFromImport(_:)" in graph.writers_of(item)
    assert "Session::setEmailFromSignup(_:)" in graph.writers_of(item)
    assert "Session::matchesStoredEmail(_:)" in graph.readers_of(item)


def test_concurrency_writer_of_ui_bound_property(graph):
    item = "prop:Session.statusText"
    assert "Session::refreshStatusInBackground()" in graph.writers_of(item)
    facts = graph.functions["Session::refreshStatusInBackground()"]
    assert facts.dispatches_async is True


def test_stale_state_items_mutated_without_recomputing_total(graph):
    items_item = "prop:Cart.items"
    total_item = "prop:Cart.total"
    assert "Cart::addItemWithoutUpdatingTotal:" in graph.mutators_of(items_item)
    assert "Cart::addItemWithoutUpdatingTotal:" not in graph.mutators_of(total_item)
    # the control updates both in the same method
    assert "Cart::addItemAndUpdateTotal:" in graph.mutators_of(items_item)
    assert "Cart::addItemAndUpdateTotal:" in graph.mutators_of(total_item)


def test_boundaries_reads_the_items_property(graph):
    assert "Cart::lastItemPrice" in graph.readers_of("prop:Cart.items")
    assert "Cart::lastItemPriceSafe" in graph.readers_of("prop:Cart.items")


def test_lost_data_writer_of_profile_name_and_its_persisted_key(graph):
    assert "Cart::updateProfileName:" in graph.writers_of("prop:Cart.profileName")
    assert "Cart::updateProfileName:" in graph.writers_of("defaults:profileName")


# --- seeded key (persisted) and notification accesses are found, with key constants resolved ----


def test_persisted_key_constants_are_resolved_to_their_literal(graph):
    assert "defaults:sessionToken" in graph.items  # from Session.sessionTokenKey
    assert "defaults:cartTotal" in graph.items  # from kCartTotalKey
    assert "Session::persistToken(_:)" in graph.writers_of("defaults:sessionToken")
    assert "Session::loadToken()" in graph.readers_of("defaults:sessionToken")
    assert "Cart::saveTotal" in graph.writers_of("defaults:cartTotal")
    assert "Cart::loadTotal" in graph.readers_of("defaults:cartTotal")


def test_notification_post_and_observe_are_found(graph):
    assert "Session::notifyExpired()" in graph.writers_of("notification:SessionDidExpire")
    assert "Session::observeExpired()" in graph.readers_of("notification:SessionDidExpire")
    assert "Cart::notifyUpdated" in graph.writers_of("notification:CartDidUpdateNotification")
    assert "Cart::observeUpdated" in graph.readers_of("notification:CartDidUpdateNotification")


def test_coding_key_mismatch_and_match_are_both_found(graph):
    # SEEDED: asymmetric_round_trip -- Cart encodes "cartItems" but decodes "items": two different items
    assert "Cart::encodeWithCoder:" in graph.writers_of("coding:Cart.cartItems")
    assert graph.readers_of("coding:Cart.cartItems") == []
    assert "Cart::initWithCoder:" in graph.readers_of("coding:Cart.items")
    assert graph.writers_of("coding:Cart.items") == []
    # CONTROL: CartSafe uses the same key on both sides
    assert "CartSafe::encodeWithCoder:" in graph.writers_of("coding:CartSafe.items")
    assert "CartSafe::initWithCoder:" in graph.readers_of("coding:CartSafe.items")


# --- pairing (Phase 3) reflects the seeded mismatches and controls -------------------------------


def test_asymmetric_round_trip_pair_has_no_matching_partner(graph):
    cart_pairs = [p for p in graph.pairs_for_item("coding:Cart.cartItems") if p.kind == "encode_decode"]
    assert len(cart_pairs) == 1
    assert cart_pairs[0].first == ["Cart::encodeWithCoder:"]
    assert cart_pairs[0].second == []  # the matching initWithCoder: decodes a different key


def test_control_encode_decode_pair_is_complete(graph):
    safe_pairs = [p for p in graph.pairs_for_item("coding:CartSafe.items") if p.kind == "encode_decode"]
    assert len(safe_pairs) == 1
    assert safe_pairs[0].first == ["CartSafe::encodeWithCoder:"]
    assert safe_pairs[0].second == ["CartSafe::initWithCoder:"]


def test_save_load_pair_for_cart_total_is_complete(graph):
    pairs = [p for p in graph.pairs_for_item("defaults:cartTotal") if p.kind == "save_load"]
    assert len(pairs) == 1
    assert pairs[0].first == ["Cart::saveTotal"]
    assert pairs[0].second == ["Cart::loadTotal"]
