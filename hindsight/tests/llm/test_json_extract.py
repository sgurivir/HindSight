"""Tests for `hindsight.llm.json_extract` — the balanced-brace, string-aware
JSON scanner shared by `stages.py` (stage output) and `tool_protocol.py`
(tool-call requests).
"""

from __future__ import annotations

from hindsight.llm.json_extract import (
    find_all_json_arrays,
    find_all_json_object_spans,
    find_all_json_objects,
)


def test_finds_simple_object():
    assert find_all_json_objects('{"a": 1}') == ['{"a": 1}']


def test_finds_simple_array():
    assert find_all_json_arrays('[1, 2, 3]') == ['[1, 2, 3]']


def test_ignores_brace_inside_string():
    content = '{"command": "grep -n \'}\' a.m"}'
    assert find_all_json_objects(content) == [content]


def test_ignores_bracket_inside_string():
    content = '["a[not-closed", "b]"]'
    assert find_all_json_arrays(content) == [content]


def test_handles_escaped_quote_before_brace():
    """A `\\"` immediately before what would otherwise look like the string's
    closing quote must not end the string early, or the brace that follows
    inside the (still-open) string would be mistaken for a structural one."""
    content = r'{"note": "says \"close early}\" but is not"}'
    assert find_all_json_objects(content) == [content]


def test_handles_escaped_backslash_before_quote():
    """`\\\\"` is an escaped backslash followed by a real closing quote, not
    an escaped quote — the scanner must count escapes in pairs."""
    content = r'{"path": "C:\\", "tool": "x"}'
    assert find_all_json_objects(content) == [content]


def test_unbalanced_object_returns_no_match():
    assert find_all_json_objects('{"a": 1') == []


def test_unbalanced_array_returns_no_match():
    assert find_all_json_arrays('[1, 2, 3') == []


def test_nested_object_yields_both_outer_and_inner_candidates():
    content = '{"outer": {"inner": 1}}'
    results = find_all_json_objects(content)
    assert content in results
    assert '{"inner": 1}' in results


def test_largest_first_ordering():
    content = '{"a": 1} {"a": 1, "b": 2}'
    results = find_all_json_objects(content)
    assert results[0] == '{"a": 1, "b": 2}'
    assert results[1] == '{"a": 1}'


def test_invalid_json_candidate_is_excluded_from_objects():
    content = '{"a": }'
    assert find_all_json_objects(content) == []


# ----------------------------------------------------------------------
# find_all_json_object_spans — order-preserving, includes invalid JSON
# ----------------------------------------------------------------------


def test_spans_preserve_order_of_appearance():
    content = '{"a": 1} then {"a": 1, "b": 2}'
    assert find_all_json_object_spans(content) == ['{"a": 1}', '{"a": 1, "b": 2}']


def test_spans_include_unparseable_candidates():
    content = '{"tool": "readFile", "path": }'
    assert find_all_json_object_spans(content) == [content]


def test_spans_are_string_aware_too():
    content = '{"command": "grep -n \'}\' a.m"}'
    assert find_all_json_object_spans(content) == [content]
