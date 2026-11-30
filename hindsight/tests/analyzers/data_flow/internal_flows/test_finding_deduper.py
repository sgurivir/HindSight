"""Tests for finding_deduper.py — duplicates merged by data item, category and location."""

import logging

from hindsight.analyzers.data_flow.internal_flows.finding_deduper import deduplicate_findings


def _finding(**overrides) -> dict:
    finding = {
        "category": "contract_mismatch",
        "data_item": "prop:Cart.total",
        "file": "Cart.m",
        "line": 42,
        "summary": "total not recomputed",
        "failure_scenario": "Remove last item; total keeps old value.",
        "evidence": [{"function": "Cart::removeItem:", "file": "Cart.m", "line": 40}],
        "confidence": 0.8,
    }
    finding.update(overrides)
    return finding


def test_exact_duplicates_are_merged_keeping_best_evidence():
    weak = _finding(evidence=[], confidence=0.9)
    strong = _finding(evidence=[
        {"function": "Cart::removeItem:", "file": "Cart.m", "line": 40},
        {"function": "Cart::total", "file": "Cart.m", "line": 10},
    ], confidence=0.6)

    result = deduplicate_findings([weak, strong])

    assert len(result) == 1
    assert result[0]["evidence"] == strong["evidence"]
    assert result[0]["merged_count"] == 2
    assert result[0]["locations"] == [{"file": "Cart.m", "line": 42}]


def test_ties_broken_by_confidence():
    low = _finding(confidence=0.4)
    high = _finding(confidence=0.9)

    result = deduplicate_findings([low, high])

    assert len(result) == 1
    assert result[0]["confidence"] == 0.9
    assert result[0]["merged_count"] == 2


def test_different_location_is_not_merged():
    a = _finding(line=42)
    b = _finding(line=99)

    result = deduplicate_findings([a, b])

    assert len(result) == 2
    assert all(issue["merged_count"] == 1 for issue in result)
    assert all(len(issue["locations"]) == 1 for issue in result)


def test_different_data_item_or_category_is_not_merged():
    a = _finding(data_item="prop:Cart.total")
    b = _finding(data_item="prop:Cart.items")
    c = _finding(category="lost_data")

    result = deduplicate_findings([a, b, c])

    assert len(result) == 3


def test_single_finding_gets_its_own_location_and_merged_count_one():
    result = deduplicate_findings([_finding()])

    assert result[0]["locations"] == [{"file": "Cart.m", "line": 42}]
    assert result[0]["merged_count"] == 1


def test_empty_input_returns_empty_list():
    assert deduplicate_findings([]) == []


def test_finding_with_unparseable_line_is_dropped_with_a_warning(caplog):
    good = _finding(line=42)
    bad = _finding(line="not-a-number")

    with caplog.at_level(logging.WARNING):
        result = deduplicate_findings([good, bad])

    assert len(result) == 1
    assert result[0]["locations"] == [{"file": "Cart.m", "line": 42}]
    assert any("unparseable line" in r.message for r in caplog.records)


def test_finding_with_missing_line_defaults_to_zero_without_a_warning(caplog):
    missing = _finding()
    del missing["line"]

    with caplog.at_level(logging.WARNING):
        result = deduplicate_findings([missing])

    assert result[0]["locations"] == [{"file": "Cart.m", "line": 0}]
    assert not any("unparseable line" in r.message for r in caplog.records)
