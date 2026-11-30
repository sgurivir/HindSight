"""String-aware JSON extraction from LLM response text.

`find_all_json_objects` / `find_all_json_arrays` are identical in behavior to
the old `BaseIterativeAnalyzer._find_all_json_objects/_arrays`: scan the text
for balanced `{}` or `[]` regions, parse-test each candidate, return the valid
ones sorted by size (largest first). Braces/brackets inside JSON strings are
ignored so embedded source code does not corrupt the boundary.

The stage-specific extractors in `stages.py` use these to find the FIRST
candidate matching the expected shape (largest first), unlike the legacy
`clean_json_response` which returns the LAST valid JSON in the response.

`find_all_json_object_spans` exposes the same balanced-region scan without
the size re-sort or the parse-success filter, in order of appearance —
`tool_protocol.extract_tool_requests` needs both of those properties: tool
calls must stay in the order the model emitted them, and a span that looks
like a tool call but fails to parse is worth a warning instead of silence.
"""

from __future__ import annotations

import json
from typing import List


def find_all_json_objects(content: str) -> List[str]:
    """Return every balanced JSON object in `content`, largest first.

    Each returned string is guaranteed to parse with `json.loads`. Braces
    inside string literals do not affect matching.
    """
    return _scan(content, open_char="{", close_char="}")


def find_all_json_arrays(content: str) -> List[str]:
    """Return every balanced JSON array in `content`, largest first.

    Each returned string is guaranteed to parse with `json.loads`. Brackets
    inside string literals do not affect matching.
    """
    return _scan(content, open_char="[", close_char="]")


def find_all_json_object_spans(content: str) -> List[str]:
    """Return every balanced `{...}` region in `content`, in order of
    appearance — valid JSON or not.

    Unlike `find_all_json_objects`, candidates are neither filtered by
    `json.loads` success nor re-sorted by size. Callers that need to tell a
    malformed tool-call candidate from one that simply isn't present (e.g.
    `tool_protocol.extract_tool_requests`, which must preserve call order and
    warn on unparseable candidates) use this instead.
    """
    return _scan_spans(content, open_char="{", close_char="}")


def _scan(content: str, *, open_char: str, close_char: str) -> List[str]:
    candidates = [
        snippet for snippet in _scan_spans(content, open_char=open_char, close_char=close_char)
        if _parses(snippet)
    ]
    candidates.sort(key=len, reverse=True)
    return candidates


def _parses(snippet: str) -> bool:
    try:
        json.loads(snippet)
        return True
    except json.JSONDecodeError:
        return False


def _scan_spans(content: str, *, open_char: str, close_char: str) -> List[str]:
    """Return every balanced `open_char...close_char` region, in order of
    appearance, regardless of whether it parses as JSON.

    Braces/brackets inside string literals (tracked with escape-aware quote
    detection) do not affect matching.
    """
    spans: list[str] = []
    n = len(content)
    for i, ch in enumerate(content):
        if ch != open_char:
            continue
        depth = 1
        in_string = False
        j = i + 1
        while j < n:
            c = content[j]
            if in_string:
                if c == "\\":
                    j += 2
                    continue
                if c == '"':
                    in_string = False
            else:
                if c == '"':
                    in_string = True
                elif c == open_char:
                    depth += 1
                elif c == close_char:
                    depth -= 1
                    if depth == 0:
                        spans.append(content[i:j + 1])
                        break
            j += 1
    return spans
