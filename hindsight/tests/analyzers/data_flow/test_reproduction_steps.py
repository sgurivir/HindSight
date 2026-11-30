"""Tests for reproduction_steps.py — normalizing the LLM's steps and spotting stale cached results."""

from hindsight.analyzers.data_flow.reproduction_steps import (
    lacks_reproduction_steps,
    normalize_reproduction_steps,
    step_location,
    with_reproduction_steps,
)


def test_normalize_keeps_order_and_fills_the_stable_shape():
    steps = normalize_reproduction_steps([
        "The user opens the cart.",
        {"step": "setTotal: stores nil.", "function": "Cart::setTotal:", "file": "Cart.m", "start_line": 38, "end_line": 41},
        {"description": "display unwraps total.", "file_path": "Cart.m", "line": "60"},
    ])

    assert steps == [
        {"step": "The user opens the cart.", "file": "", "start_line": None, "end_line": None, "function": ""},
        {"step": "setTotal: stores nil.", "file": "Cart.m", "start_line": 38, "end_line": 41, "function": "Cart::setTotal:"},
        {"step": "display unwraps total.", "file": "Cart.m", "start_line": 60, "end_line": 60, "function": ""},
    ]


def test_normalize_drops_empty_steps_and_fixes_bad_ranges():
    steps = normalize_reproduction_steps([
        {"step": "  "}, 42, None,
        {"step": "reversed", "file": "A.m", "start_line": 9, "end_line": 3},
        {"step": "only end", "file": "A.m", "end_line": 7},
        {"step": "bad lines", "file": "A.m", "start_line": "x", "end_line": -1},
    ])

    assert [(s["step"], s["start_line"], s["end_line"]) for s in steps] == [
        ("reversed", 3, 9), ("only end", 7, 7), ("bad lines", None, None),
    ]


def test_normalize_returns_empty_list_for_non_lists():
    assert normalize_reproduction_steps(None) == []
    assert normalize_reproduction_steps("step one") == []


def test_step_location_formats():
    assert step_location({"file": "A.m", "start_line": 3, "end_line": 9}) == "A.m:3-9"
    assert step_location({"file": "A.m", "start_line": 3, "end_line": 3}) == "A.m:3"
    assert step_location({"file": "A.m", "start_line": None, "end_line": None}) == "A.m"
    assert step_location({"file": "", "start_line": 3, "end_line": 3}) == ""


def test_with_reproduction_steps_adds_an_empty_list_when_missing():
    assert with_reproduction_steps({"summary": "x"}) == {"summary": "x", "reproduction_steps": []}


def test_lacks_reproduction_steps():
    assert lacks_reproduction_steps([{"summary": "old"}])
    assert not lacks_reproduction_steps([{"summary": "new", "reproduction_steps": []}])
    assert not lacks_reproduction_steps([])
    assert not lacks_reproduction_steps(None)
