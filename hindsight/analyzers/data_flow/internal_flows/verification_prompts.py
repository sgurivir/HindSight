"""
Verification Prompts - loads and fills the Phase 8 adversarial-verification templates.

The prompt text lives in `hindsight/core/prompts/internal_flows/verifyFinding*.md`.
"""

from typing import Any, Dict

from ....core.prompts.prompt_files import read_prompt_file
from ..reproduction_steps import normalize_reproduction_steps, step_location


def system_prompt(code_tools: str) -> str:
    return read_prompt_file("internal_flows/verifyFindingSystem.md").replace("{code_tools}", code_tools)


def user_prompt(finding: Dict[str, Any]) -> str:
    return (
        read_prompt_file("internal_flows/verifyFindingUser.md")
        .replace("{category}", str(finding.get("category", "")))
        .replace("{data_item}", str(finding.get("data_item", "")))
        .replace("{file}", str(finding.get("file", "")))
        .replace("{line}", str(finding.get("line", "")))
        .replace("{confidence}", str(finding.get("confidence", "")))
        .replace("{summary}", str(finding.get("summary", "")))
        .replace("{failure_scenario}", str(finding.get("failure_scenario", "")))
        .replace("{evidence}", _format_evidence(finding.get("evidence")))
        .replace("{reproduction_steps}", _format_steps(finding.get("reproduction_steps")))
    )


def final_answer_prompt() -> str:
    return read_prompt_file("internal_flows/verifyFindingFinalAnswer.md")


def _format_steps(steps: Any) -> str:
    lines = []
    for number, step in enumerate(normalize_reproduction_steps(steps), 1):
        where = " ".join(part for part in (f"`{step['function']}`" if step["function"] else "", step_location(step)) if part)
        lines.append(f"{number}. {step['step']}" + (f" ({where})" if where else ""))
    return "\n".join(lines) if lines else "(none given)"


def _format_evidence(evidence: Any) -> str:
    if not isinstance(evidence, list) or not evidence:
        return "(none given)"
    lines = []
    for item in evidence:
        if not isinstance(item, dict):
            continue
        location = f"{item.get('file', '')}:{item.get('line', '')}".strip(":")
        role = item.get("role", "")
        detail = item.get("detail", "")
        lines.append(
            f"- `{item.get('function', '')}`"
            + (f" ({location})" if location else "")
            + (f" [{role}]" if role else "")
            + (f": {detail}" if detail else "")
        )
    return "\n".join(lines) if lines else "(none given)"
