"""
Logic-check prompts (Phase 7) — loads and fills the logicCheck*.md templates.

The prompt text lives in `hindsight/core/prompts/internal_flows/logicCheck*.md`.
"""

import json
from typing import Any, List

from ....core.prompts.prompt_files import read_prompt_file
from .work_units import UNIT_DATA_ITEM, UNIT_HOP, UNIT_PAIR, WorkUnit


def system_prompt(code_tools: str, catalog_tools: str, category_ids: List[str]) -> str:
    return (
        read_prompt_file("internal_flows/logicCheckSystem.md")
        .replace("{category_ids}", ", ".join(category_ids))
        .replace("{code_tools}", code_tools)
        .replace("{catalog_tools}", catalog_tools)
    )


def user_prompt(unit: WorkUnit) -> str:
    """Build the user prompt for one work unit, picking the template that matches its type."""
    if unit.unit_type == UNIT_PAIR:
        return _pair_user_prompt(unit)
    if unit.unit_type == UNIT_DATA_ITEM:
        return _data_item_user_prompt(unit)
    if unit.unit_type == UNIT_HOP:
        return _hop_user_prompt(unit)
    raise ValueError(f"Unknown work unit type: {unit.unit_type}")


def final_answer_prompt() -> str:
    return read_prompt_file("internal_flows/logicCheckFinalAnswer.md")


def _pair_user_prompt(unit: WorkUnit) -> str:
    pair = unit.pair or {}
    return (
        read_prompt_file("internal_flows/logicCheckPairUser.md")
        .replace("{pair_kind}", str(pair.get("kind", "")))
        .replace("{owning_class}", str(pair.get("owning_class", "")))
        .replace("{first_functions}", _format_names(pair.get("first", [])))
        .replace("{second_functions}", _format_names(pair.get("second", [])))
        .replace("{data_items}", _format_names(unit.data_items))
        .replace("{contracts}", _format_json(unit.contracts))
        .replace("{hints}", _format_json(unit.hints))
    )


def _data_item_user_prompt(unit: WorkUnit) -> str:
    data_item = unit.data_items[0] if unit.data_items else ""
    return (
        read_prompt_file("internal_flows/logicCheckItemUser.md")
        .replace("{data_item}", data_item)
        .replace("{functions}", _format_names(unit.functions))
        .replace("{contracts}", _format_json(unit.contracts))
        .replace("{hints}", _format_json(unit.hints))
    )


def _hop_user_prompt(unit: WorkUnit) -> str:
    return (
        read_prompt_file("internal_flows/logicCheckHopUser.md")
        .replace("{functions}", _format_names(unit.functions))
        .replace("{data_items}", _format_names(unit.data_items))
        .replace("{contracts}", _format_json(unit.contracts))
        .replace("{hints}", _format_json(unit.hints))
    )


def _format_names(names: List[str]) -> str:
    return ", ".join(f"`{name}`" for name in names) if names else "none"


def _format_json(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True)
