"""
Function Contract Prompts - loads and fills the Phase 4 prompt templates.

The prompt text lives in `hindsight/core/prompts/internal_flows/contract*.md`.
"""

from typing import List

from ....core.prompts.prompt_files import read_prompt_file
from .models import StateAccess


def system_prompt(code_tools: str) -> str:
    return read_prompt_file("internal_flows/contractSystem.md").replace("{code_tools}", code_tools)


def user_prompt(
    function: str,
    file: str,
    callers: List[str],
    callees: List[str],
    accesses: List[StateAccess],
) -> str:
    return (
        read_prompt_file("internal_flows/contractUser.md")
        .replace("{function}", function)
        .replace("{file}", file or "unknown")
        .replace("{callers}", _format_names(callers, "none in the call graph"))
        .replace("{callees}", _format_names(callees, "none in the call graph"))
        .replace("{state_accesses}", _format_accesses(accesses))
    )


def final_answer_prompt() -> str:
    return read_prompt_file("internal_flows/contractFinalAnswer.md")


def _format_names(names: List[str], empty_text: str) -> str:
    return ", ".join(f"`{name}`" for name in names) if names else empty_text


def _format_accesses(accesses: List[StateAccess]) -> str:
    if not accesses:
        return "(none found)"
    return "\n".join(
        f"- {a.kind} `{a.data_item}` at {a.file}:{a.line}: `{a.snippet}`" for a in accesses
    )
