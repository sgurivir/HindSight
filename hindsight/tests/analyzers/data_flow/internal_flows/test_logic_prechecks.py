"""Tests for logic_prechecks.py — one positive and one negative case per Phase 6 check."""

from hindsight.analyzers.data_flow.internal_flows.logic_prechecks import run_prechecks
from hindsight.analyzers.data_flow.internal_flows.models import (
    ACCESS_READ,
    ACCESS_WRITE,
    FLAG_FORCE_UNWRAP,
    FLAG_NIL_CHECKED,
    FLAG_NIL_VALUE,
    ITEM_CODING,
    ITEM_DEFAULTS,
    ITEM_NOTIFICATION,
    ITEM_PROPERTY,
    PAIR_ADD_REMOVE,
    DataItem,
    PairedOperation,
    StateAccess,
)


class FakeGraph:
    """Minimal stand-in for `DataFlowGraph`: only what the Phase 6 checks read."""

    def __init__(self, items, accesses=None, pairs=None):
        self.items = {item.item_id: item for item in items}
        self._accesses = accesses or []
        self.pairs = pairs or []

    def accesses_to(self, item_id):
        return [access for access in self._accesses if access.data_item == item_id]

    def pairs_for_item(self, item_id):
        return [pair for pair in self.pairs if item_id in pair.data_items]


def _access(function, item_id, kind, flags=(), file="F.m", line=1, snippet=""):
    return StateAccess(function=function, data_item=item_id, kind=kind, file=file, line=line, snippet=snippet, flags=flags)


# --- nil_mismatch ----------------------------------------------------------------------


def test_nil_mismatch_found_when_nilable_writer_meets_unchecked_force_unwrap():
    item = DataItem(
        item_id="prop:Session.token",
        item_type=ITEM_PROPERTY,
        owning_class="Session",
        writers=["Session::clear"],
        readers=["Session::use"],
    )
    accesses = [
        _access("Session::clear", item.item_id, ACCESS_WRITE, flags=(FLAG_NIL_VALUE,), snippet="self.token = nil;"),
        _access("Session::use", item.item_id, ACCESS_READ, flags=(FLAG_FORCE_UNWRAP,), snippet="token!.count"),
    ]
    graph = FakeGraph([item], accesses)

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    matches = [c for c in candidates if c["check"] == "nil_mismatch"]
    assert len(matches) == 1
    assert matches[0]["data_item"] == "prop:Session.token"
    roles = {e["role"] for e in matches[0]["evidence"]}
    assert roles == {"writer", "reader"}


def test_nil_mismatch_absent_when_reader_is_nil_checked():
    item = DataItem(
        item_id="prop:Session.token",
        item_type=ITEM_PROPERTY,
        owning_class="Session",
        writers=["Session::clear"],
        readers=["Session::use"],
    )
    accesses = [
        _access("Session::clear", item.item_id, ACCESS_WRITE, flags=(FLAG_NIL_VALUE,), snippet="self.token = nil;"),
        _access(
            "Session::use",
            item.item_id,
            ACCESS_READ,
            flags=(FLAG_FORCE_UNWRAP, FLAG_NIL_CHECKED),
            snippet="if let t = token { t!.count }",
        ),
    ]
    graph = FakeGraph([item], accesses)

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    assert [c for c in candidates if c["check"] == "nil_mismatch"] == []


# --- persisted_key_unmatched -------------------------------------------------------------


def test_persisted_key_unmatched_found_when_written_but_never_read():
    item = DataItem(
        item_id="defaults:apiKey",
        item_type=ITEM_DEFAULTS,
        owning_class="",
        writers=["Settings::save"],
        readers=[],
    )
    graph = FakeGraph([item])

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    matches = [c for c in candidates if c["check"] == "persisted_key_unmatched"]
    assert len(matches) == 1
    assert matches[0]["data_item"] == "defaults:apiKey"
    assert matches[0]["evidence"][0]["role"] == "writer"


def test_persisted_key_unmatched_absent_when_written_and_read():
    item = DataItem(
        item_id="defaults:apiKey",
        item_type=ITEM_DEFAULTS,
        owning_class="",
        writers=["Settings::save"],
        readers=["Settings::load"],
    )
    graph = FakeGraph([item])

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    assert [c for c in candidates if c["check"] == "persisted_key_unmatched"] == []


# --- coding_key_mismatch -----------------------------------------------------------------


def test_coding_key_mismatch_found_when_a_key_is_encoded_but_never_decoded():
    name_item = DataItem(
        item_id="coding:User.name",
        item_type=ITEM_CODING,
        owning_class="User",
        writers=["User::encode"],
        readers=["User::decode"],
    )
    email_item = DataItem(
        item_id="coding:User.email",
        item_type=ITEM_CODING,
        owning_class="User",
        writers=["User::encode"],
        readers=[],
    )
    graph = FakeGraph([name_item, email_item])

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    matches = [c for c in candidates if c["check"] == "coding_key_mismatch"]
    assert len(matches) == 1
    assert matches[0]["data_item"] == "coding:User"
    assert "email" in matches[0]["summary"]
    assert any(e["role"] == "encoder" for e in matches[0]["evidence"])


def test_coding_key_mismatch_absent_when_encode_and_decode_keys_match():
    name_item = DataItem(
        item_id="coding:User.name",
        item_type=ITEM_CODING,
        owning_class="User",
        writers=["User::encode"],
        readers=["User::decode"],
    )
    graph = FakeGraph([name_item])

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    assert [c for c in candidates if c["check"] == "coding_key_mismatch"] == []


# --- notification_unmatched ---------------------------------------------------------------


def test_notification_unmatched_found_when_posted_with_no_observer():
    item = DataItem(
        item_id="notification:DidLogOut",
        item_type=ITEM_NOTIFICATION,
        owning_class="",
        writers=["Session::logOut"],
        readers=[],
    )
    graph = FakeGraph([item])

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    matches = [c for c in candidates if c["check"] == "notification_unmatched"]
    assert len(matches) == 1
    assert matches[0]["evidence"][0]["role"] == "poster"


def test_notification_unmatched_absent_when_posted_and_observed():
    item = DataItem(
        item_id="notification:DidLogOut",
        item_type=ITEM_NOTIFICATION,
        owning_class="",
        writers=["Session::logOut"],
        readers=["ProfileView::onLogOut"],
    )
    graph = FakeGraph([item])

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    assert [c for c in candidates if c["check"] == "notification_unmatched"] == []


# --- pair_missing_partner ------------------------------------------------------------------


def test_pair_missing_partner_found_when_second_side_is_empty():
    pair = PairedOperation(
        kind=PAIR_ADD_REMOVE,
        owning_class="Observer",
        first=["Observer::addObserver"],
        second=[],
        data_items=["notification:Changed"],
    )
    graph = FakeGraph([], pairs=[pair])

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    matches = [c for c in candidates if c["check"] == "pair_missing_partner"]
    assert len(matches) == 1
    assert matches[0]["data_item"] == "notification:Changed"
    assert matches[0]["evidence"][0]["role"] == "first"


def test_pair_missing_partner_absent_when_both_sides_present():
    pair = PairedOperation(
        kind=PAIR_ADD_REMOVE,
        owning_class="Observer",
        first=["Observer::addObserver"],
        second=["Observer::removeObserver"],
        data_items=["notification:Changed"],
    )
    graph = FakeGraph([], pairs=[pair])

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    assert [c for c in candidates if c["check"] == "pair_missing_partner"] == []


# --- units_mismatch -------------------------------------------------------------------------


def test_units_mismatch_found_when_writers_use_different_scale_factors():
    item = DataItem(
        item_id="prop:Session.expiry",
        item_type=ITEM_PROPERTY,
        owning_class="Session",
        writers=["Session::writeMillis", "Session::writeSeconds"],
        readers=[],
    )
    accesses = [
        _access(
            "Session::writeMillis",
            item.item_id,
            ACCESS_WRITE,
            snippet="self.expiry = value * 1000",
        ),
        _access(
            "Session::writeSeconds",
            item.item_id,
            ACCESS_WRITE,
            snippet="self.expiry = date.timeIntervalSince1970",
        ),
    ]
    graph = FakeGraph([item], accesses)

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    matches = [c for c in candidates if c["check"] == "units_mismatch"]
    assert len(matches) == 1
    assert matches[0]["data_item"] == "prop:Session.expiry"
    assert len(matches[0]["evidence"]) == 2


def test_units_mismatch_absent_when_writers_agree_on_scale():
    item = DataItem(
        item_id="prop:Session.expiry",
        item_type=ITEM_PROPERTY,
        owning_class="Session",
        writers=["Session::writeA", "Session::writeB"],
        readers=[],
    )
    accesses = [
        _access("Session::writeA", item.item_id, ACCESS_WRITE, snippet="self.expiry = value * 1000"),
        _access("Session::writeB", item.item_id, ACCESS_WRITE, snippet="self.expiry = other * 1000"),
    ]
    graph = FakeGraph([item], accesses)

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    assert [c for c in candidates if c["check"] == "units_mismatch"] == []


def _two_writer_graph(snippet_a: str, snippet_b: str):
    item = DataItem(
        item_id="prop:Session.durationSeconds",
        item_type=ITEM_PROPERTY,
        owning_class="Session",
        writers=["Session::writeA", "Session::writeB"],
        readers=[],
    )
    accesses = [
        _access("Session::writeA", item.item_id, ACCESS_WRITE, snippet=snippet_a),
        _access("Session::writeB", item.item_id, ACCESS_WRITE, snippet=snippet_b),
    ]
    return FakeGraph([item], accesses)


def test_units_mismatch_found_when_one_writer_scales_and_another_does_not():
    graph = _two_writer_graph("self.durationSeconds = Double(ms)", "self.durationSeconds = Double(ms) / 1000.0")

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    assert [c["data_item"] for c in candidates if c["check"] == "units_mismatch"] == ["prop:Session.durationSeconds"]


def test_units_mismatch_ignores_literal_resets():
    graph = _two_writer_graph("self.durationSeconds = 0", "self.durationSeconds = Double(ms) / 1000.0")

    candidates = run_prechecks(graph, contracts={}, item_ids=None)

    assert [c for c in candidates if c["check"] == "units_mismatch"] == []


# --- item_ids filtering -----------------------------------------------------------------------


def test_item_ids_filter_limits_checks_to_the_given_items():
    included = DataItem(
        item_id="defaults:a", item_type=ITEM_DEFAULTS, owning_class="", writers=["X::save"], readers=[]
    )
    excluded = DataItem(
        item_id="defaults:b", item_type=ITEM_DEFAULTS, owning_class="", writers=["Y::save"], readers=[]
    )
    graph = FakeGraph([included, excluded])

    candidates = run_prechecks(graph, contracts={}, item_ids={"defaults:a"})

    data_items = {c["data_item"] for c in candidates}
    assert data_items == {"defaults:a"}
