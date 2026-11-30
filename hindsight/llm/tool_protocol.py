"""JSON-embedded tool-request protocol.

This is how tool calls travel between the model and the orchestrator:

  - The system prompt instructs the model to emit JSON like::

        ```json
        {"tool": "readFile", "path": "src/foo.swift", "reason": "..."}
        ```

  - The model puts that JSON anywhere in its response text.
  - `extract_tool_requests()` scans the text with a balanced, string-aware
    brace scanner and returns every JSON object with a `tool` key.
  - Each request becomes a `ToolCall(name, args)` that the orchestrator hands
    to `ToolRegistry`.

This is intentionally NOT the provider-native tool-use API. Keeping tool calls
in plaintext JSON means the same prompts work across providers and we can log
the exact bytes the model emitted.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from hindsight.utils.log_util import get_logger

from .json_extract import find_all_json_object_spans

logger = get_logger(__name__)


@dataclass(frozen=True)
class ToolCall:
    """One tool call extracted from a model response."""

    name: str
    args: Dict[str, Any]

    def make_id(self, iteration: int, index: int) -> str:
        """Build a stable id for conversation logging.

        Matches the legacy format `json_tool_{iter}_{idx}` so existing
        conversation logs stay readable across the migration.
        """
        return f"json_tool_{iteration}_{index}"


def extract_tool_requests(content: str) -> List[ToolCall]:
    """Return every JSON tool request embedded in `content`.

    Scans `content` for every balanced, string-aware `{...}` region (the same
    scanner `stages.py` uses for stage output) in order of appearance, and
    keeps the ones that parse as a JSON object with a `"tool"` key. Duplicates
    are de-duped by exact-string match. A candidate that contains `"tool"` as
    a substring but fails to parse as JSON is logged at `warning` rather than
    silently dropped, since that usually means the model emitted malformed
    tool-call JSON worth surfacing.
    """
    seen: set[str] = set()
    requests: list[ToolCall] = []
    for span in find_all_json_object_spans(content):
        if span in seen:
            continue
        seen.add(span)

        try:
            parsed = json.loads(span)
        except json.JSONDecodeError as exc:
            if '"tool"' in span:
                logger.warning(f"Unparseable tool-call candidate ignored ({exc}): {span!r}")
            continue

        if not isinstance(parsed, dict) or "tool" not in parsed:
            continue
        name = str(parsed.get("tool"))
        args = {k: v for k, v in parsed.items() if k != "tool"}
        requests.append(ToolCall(name=name, args=args))
    return requests


def extract_answer_block(content: str, key: str) -> Optional[Dict[str, Any]]:
    """Return the first JSON object in `content` that holds `key` and is not a tool request.

    Used for an LLM's final-answer block (e.g. `{"contract": {...}}`,
    `{"is_sink": true, "reason": "...", "category": "..."}`), as opposed to a
    `{"tool": ...}` request. Scans with the same balanced, string-aware
    scanner as `extract_tool_requests`, so a `}` inside a string value cannot
    split the match.
    """
    for span in find_all_json_object_spans(content):
        try:
            parsed = json.loads(span)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and key in parsed and "tool" not in parsed:
            return parsed
    return None


def make_legacy_tool_use_block(call: ToolCall) -> Dict[str, Any]:
    """Shape a `ToolCall` into the legacy `tool_use` dict expected by old
    `Tools.execute_tool_use`.

    Used during the transition while orchestration is still mid-migration.
    The new `ToolRegistry` consumes `ToolCall` directly and ignores this.
    """
    return {
        "id": f"json_{call.name}_{int(time.time())}",
        "name": call.name,
        "input": dict(call.args),
    }
