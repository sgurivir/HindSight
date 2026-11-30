"""Tests for the pydantic tool-argument models generated in `hindsight.llm.tools.schemas`.

Phase 3.1 of `docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`: a pydantic model is
generated per `TOOL_DEFINITIONS` entry, and `validate_tool_arguments` replaces
the hand-written `validate_tool_parameters` / `normalize_parameters` pair.
"""

from __future__ import annotations

import logging

import pytest
from pydantic import BaseModel

from hindsight.llm.tools.schemas import (
    TOOL_DEFINITIONS,
    _build_tool_model,
    get_tool_model,
    get_tool_names,
    validate_tool_arguments,
)

_TOOL_NAMES = get_tool_names()


@pytest.mark.parametrize("tool_name", _TOOL_NAMES)
def test_model_is_generated_for_every_tool(tool_name: str) -> None:
    model = get_tool_model(tool_name)
    assert model is not None
    assert issubclass(model, BaseModel)
    assert set(model.model_fields) == set(TOOL_DEFINITIONS[tool_name]["parameters"])


@pytest.mark.parametrize("tool_name", _TOOL_NAMES)
def test_required_parameters_are_enforced(tool_name: str) -> None:
    tool_def = TOOL_DEFINITIONS[tool_name]
    required = [name for name, d in tool_def["parameters"].items() if d.get("required")]
    if not required:
        pytest.skip(f"{tool_name} has no required parameters")
    _, err = validate_tool_arguments(tool_name, {})
    assert err is not None
    for name in required:
        assert f"Missing required parameter: {name}" in err


@pytest.mark.parametrize("tool_name", _TOOL_NAMES)
def test_optional_parameters_are_not_required(tool_name: str) -> None:
    tool_def = TOOL_DEFINITIONS[tool_name]
    required = {name for name, d in tool_def["parameters"].items() if d.get("required")}
    minimal_args = {name: _sample_value(d) for name, d in tool_def["parameters"].items() if name in required}
    normalized, err = validate_tool_arguments(tool_name, minimal_args)
    assert err is None, f"{tool_name} should validate with only its required fields: {err}"
    for name in tool_def["parameters"]:
        if name not in required:
            assert name not in normalized or normalized[name] is None


@pytest.mark.parametrize("tool_name", _TOOL_NAMES)
def test_aliases_map_to_canonical_names(tool_name: str) -> None:
    tool_def = TOOL_DEFINITIONS[tool_name]
    aliases = tool_def.get("aliases", {})
    if not aliases:
        pytest.skip(f"{tool_name} declares no aliases")
    required = {name for name, d in tool_def["parameters"].items() if d.get("required")}
    for alias, canonical in aliases.items():
        args = {name: _sample_value(d) for name, d in tool_def["parameters"].items() if name in required}
        args.pop(canonical, None)
        args[alias] = _sample_value(tool_def["parameters"][canonical])
        normalized, err = validate_tool_arguments(tool_name, args)
        assert err is None, f"{tool_name}: alias '{alias}' -> '{canonical}' failed: {err}"
        assert canonical in normalized
        assert alias not in normalized


@pytest.mark.parametrize("tool_name", _TOOL_NAMES)
def test_wrong_type_is_rejected_with_readable_message(tool_name: str) -> None:
    tool_def = TOOL_DEFINITIONS[tool_name]
    required = {name for name, d in tool_def["parameters"].items() if d.get("required")}
    string_params = [name for name in required if tool_def["parameters"][name]["type"] == "string"]
    if not string_params:
        pytest.skip(f"{tool_name} has no required string parameter to corrupt")
    target = string_params[0]
    args = {name: _sample_value(d) for name, d in tool_def["parameters"].items() if name in required}
    args[target] = {"not": "a string"}
    _, err = validate_tool_arguments(tool_name, args)
    assert err is not None
    assert target in err


@pytest.mark.parametrize("tool_name", _TOOL_NAMES)
def test_unknown_keys_are_ignored_and_logged(tool_name: str, caplog: pytest.LogCaptureFixture) -> None:
    tool_def = TOOL_DEFINITIONS[tool_name]
    required = {name for name, d in tool_def["parameters"].items() if d.get("required")}
    args = {name: _sample_value(d) for name, d in tool_def["parameters"].items() if name in required}
    args["totallyBogusParameter"] = "x"
    with caplog.at_level(logging.DEBUG, logger="hindsight.llm.tools.schemas"):
        normalized, err = validate_tool_arguments(tool_name, args)
    assert err is None
    assert "totallyBogusParameter" not in normalized
    assert any("totallyBogusParameter" in record.message for record in caplog.records)


def test_enum_choices_are_honored() -> None:
    model = _build_tool_model(
        "fakeTool",
        {
            "description": "test",
            "parameters": {
                "mode": {"type": "string", "required": True, "enum": ["fast", "thorough"]},
            },
        },
    )
    assert model.model_validate({"mode": "fast"}).mode == "fast"
    with pytest.raises(Exception):
        model.model_validate({"mode": "bogus"})


def test_default_values_are_honored() -> None:
    model = _build_tool_model(
        "fakeTool",
        {
            "description": "test",
            "parameters": {
                "limit": {"type": "integer", "required": False, "default": 5},
            },
        },
    )
    assert model.model_validate({}).limit == 5
    assert model.model_validate({"limit": 9}).limit == 9


def _sample_value(param_def: dict) -> object:
    sample_by_type = {"string": "x", "integer": 1, "number": 1.0, "boolean": True, "array": []}
    return sample_by_type.get(param_def["type"], "x")
