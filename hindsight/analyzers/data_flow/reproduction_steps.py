"""
Reproduction steps of a data flow issue.

Both data flow modes (internal flows and the CWE Step 7) ask the LLM for a
`reproduction_steps` list: the sequence of steps that makes the issue happen,
each with the file and the line range where it happens, when one applies.
This module turns the LLM's list into one stable shape:

    {"step": str, "file": str, "start_line": int | None, "end_line": int | None, "function": str}

Steps with no text are dropped. A step with only `line` gets it as both its
start and end line. A reversed range is put in order.
"""

from typing import Any, Dict, List, Optional

REPRODUCTION_STEPS_KEY = "reproduction_steps"


def _as_line(value: Any) -> Optional[int]:
    try:
        line = int(value)
    except (TypeError, ValueError):
        return None
    return line if line > 0 else None


def _normalize_step(raw: Any) -> Optional[Dict[str, Any]]:
    if isinstance(raw, str):
        raw = {"step": raw}
    if not isinstance(raw, dict):
        return None
    text = str(raw.get("step") or raw.get("description") or "").strip()
    if not text:
        return None

    start = _as_line(raw.get("start_line"))
    end = _as_line(raw.get("end_line"))
    if start is None and end is None:
        start = end = _as_line(raw.get("line"))
    elif start is None:
        start = end
    elif end is None:
        end = start
    if start is not None and end is not None and end < start:
        start, end = end, start

    return {
        "step": text,
        "file": str(raw.get("file") or raw.get("file_path") or "").strip(),
        "start_line": start,
        "end_line": end,
        "function": str(raw.get("function") or "").strip(),
    }


def normalize_reproduction_steps(raw_steps: Any) -> List[Dict[str, Any]]:
    """Return the LLM's reproduction steps in the stable shape; [] if there are none."""
    if not isinstance(raw_steps, list):
        return []
    steps = [_normalize_step(raw) for raw in raw_steps]
    return [step for step in steps if step is not None]


def step_location(step: Dict[str, Any]) -> str:
    """`file:start-end`, `file:line` or `file` of a normalized step; '' without a file."""
    if not step.get("file"):
        return ""
    if not step.get("start_line"):
        return step["file"]
    if step.get("end_line") and step["end_line"] != step["start_line"]:
        return f"{step['file']}:{step['start_line']}-{step['end_line']}"
    return f"{step['file']}:{step['start_line']}"


def with_reproduction_steps(finding: Dict[str, Any]) -> Dict[str, Any]:
    """Return `finding` with its `reproduction_steps` normalized."""
    return {**finding, REPRODUCTION_STEPS_KEY: normalize_reproduction_steps(finding.get(REPRODUCTION_STEPS_KEY))}


def lacks_reproduction_steps(findings: Any) -> bool:
    """
    True if a cached result has a finding written before findings carried
    reproduction steps. Such a result is analyzed again, so its issues get steps.
    """
    if not isinstance(findings, list):
        return False
    return any(isinstance(f, dict) and REPRODUCTION_STEPS_KEY not in f for f in findings)
