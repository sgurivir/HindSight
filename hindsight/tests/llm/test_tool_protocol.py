"""Tests for `hindsight.llm.tool_protocol` — the JSON-embedded tool-request
extractor.

Phase 1.1 of `docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md` replaced
`_MARKDOWN_PATTERN` / `_SIMPLE_PATTERN` — which stopped at the first `}`, so
any tool argument that itself contained a `}` (a shell command with a brace, a
nested object argument) broke the match and the whole tool call was silently
dropped — with the balanced-brace, string-aware scanner in
`hindsight.llm.json_extract`.
"""

from __future__ import annotations

import json
import logging

import pytest

from hindsight.llm.tool_protocol import ToolCall, extract_tool_requests


def test_bare_tool_call_is_extracted():
    content = '{"tool": "readFile", "path": "src/foo.swift"}'
    assert extract_tool_requests(content) == [
        ToolCall(name="readFile", args={"path": "src/foo.swift"})
    ]


def test_fenced_tool_call_is_extracted():
    content = '```json\n{"tool": "readFile", "path": "src/foo.swift"}\n```'
    assert extract_tool_requests(content) == [
        ToolCall(name="readFile", args={"path": "src/foo.swift"})
    ]


def test_tool_call_with_brace_in_string_argument():
    """A shell command argument containing `}` broke `_SIMPLE_PATTERN`: the
    non-greedy `[^}]*` stopped at the first `}`, which is inside the quoted
    command, not at the end of the JSON object — so the whole candidate
    failed to parse and the call was dropped. The balanced-brace scanner
    tracks string literals, so it is not fooled by this.
    """
    content = '{"tool": "runTerminalCmd", "command": "grep -n \'}\' a.m"}'
    assert extract_tool_requests(content) == [
        ToolCall(name="runTerminalCmd", args={"command": "grep -n '}' a.m"})
    ]


def test_tool_call_with_nested_object_argument():
    """A nested-object argument (e.g. structured metadata) contains its own
    `}` before the outer object closes — same failure mode as the string
    case, via a different argument shape.
    """
    content = json.dumps({
        "tool": "writeFile",
        "path": "a.m",
        "meta": {"author": "me", "lines": 3},
    })
    assert extract_tool_requests(content) == [
        ToolCall(
            name="writeFile",
            args={"path": "a.m", "meta": {"author": "me", "lines": 3}},
        )
    ]


def test_tool_call_with_array_argument():
    content = '{"tool": "store_knowledge", "tags": ["threading", "cache"], "entity_key": "k"}'
    assert extract_tool_requests(content) == [
        ToolCall(
            name="store_knowledge",
            args={"tags": ["threading", "cache"], "entity_key": "k"},
        )
    ]


def test_non_tool_json_is_ignored():
    content = '{"result": true}'
    assert extract_tool_requests(content) == []


def test_malformed_json_is_ignored():
    content = '{"tool": "readFile", "path": }'
    assert extract_tool_requests(content) == []


def test_malformed_tool_candidate_logs_a_warning(caplog):
    content = '{"tool": "readFile", "path": }'
    with caplog.at_level(logging.WARNING, logger="hindsight.llm.tool_protocol"):
        assert extract_tool_requests(content) == []
    assert any("Unparseable tool-call candidate" in r.getMessage() for r in caplog.records)


def test_non_tool_malformed_json_does_not_warn(caplog):
    """A `{...}` candidate with no `"tool"` substring is just non-tool JSON,
    not a malformed tool call — no warning is warranted."""
    content = '{"result": }'
    with caplog.at_level(logging.WARNING, logger="hindsight.llm.tool_protocol"):
        assert extract_tool_requests(content) == []
    assert not any("Unparseable tool-call candidate" in r.getMessage() for r in caplog.records)


def test_fenced_and_bare_duplicates_are_deduped():
    call_json = '{"tool": "readFile", "path": "src/foo.swift"}'
    content = f"Here is the call:\n```json\n{call_json}\n```\nSame call bare: {call_json}"
    assert extract_tool_requests(content) == [
        ToolCall(name="readFile", args={"path": "src/foo.swift"})
    ]


def test_two_calls_in_one_reply_keep_order():
    content = (
        '{"tool": "readFile", "path": "a.swift"}\n'
        'then\n'
        '{"tool": "checkFileSize", "path": "a_much_longer_path/for/the/second/call.swift"}'
    )
    assert extract_tool_requests(content) == [
        ToolCall(name="readFile", args={"path": "a.swift"}),
        ToolCall(
            name="checkFileSize",
            args={"path": "a_much_longer_path/for/the/second/call.swift"},
        ),
    ]
