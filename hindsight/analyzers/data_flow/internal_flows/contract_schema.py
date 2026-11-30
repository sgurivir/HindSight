"""
Pydantic schema for one function's contract (Phase 4 of `--check-data-flows`).

A contract is the LLM's description of what a function promises and assumes
about its parameters, its return value, and the state it reads and writes.
Later phases (pre-checks, logic checks) only use a contract once
`validate_contract` returns no errors; an invalid answer counts as a failed
analysis and is retried.

Shape (see `docs/INTERNAL_FLOWS_PLAN.md` and `plans/INTERNAL_FLOWS.md`):

    {
      "function": "Cart::addItem:",
      "parameters": [{"name": str, "can_be_nil": bool|null, "valid_range": str,
                       "units": str, "format": str, "sentinel_values": [str|number], "assumptions": [str]}],
      "returns": {"can_be_nil": bool|null, "valid_range": str, "units": str, "format": str,
                  "sentinel_values": [str|number], "assumptions": [str], "on_error": str},
      "state_writes": [{"data_item": str, "value_shape": str, "can_be_nil": bool|null,
                         "units": str, "format": str, "conditions": str}],
      "state_reads": [{"data_item": str, "assumes": [str], "assumes_non_nil": bool|null,
                        "units": str, "format": str}],
      "error_behavior": "throws | returns_nil | returns_default | silently_returns | logs_only | none",
      "threading": str,
      "side_effects": [str]
    }

`can_be_nil` and `assumes_non_nil` are `true`, `false`, or `null` for unknown.
Empty strings mean unknown. Sentinel values may be strings or numbers (`-1`, `0`).

`validate_contract` and `normalize_contract` keep their original signatures;
internally both go through `ContractModel`, the single pydantic definition of
a valid contract.
"""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator

ERROR_BEHAVIORS = (
    "throws", "returns_nil", "returns_default", "silently_returns", "logs_only", "none",
)


def _require_non_empty(value: str) -> str:
    if not value:
        raise ValueError("must be a non-empty string")
    return value


def _require_sentinel_values(value: List[Any]) -> List[Any]:
    """Sentinel values are strings or numbers; LLMs often write `0` or `-1` unquoted."""
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (str, int, float)):
            raise ValueError("must be a list of strings or numbers")
    return value


class ParameterContract(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    can_be_nil: Optional[StrictBool] = None
    valid_range: str = ""
    units: str = ""
    format: str = ""
    sentinel_values: List[Any] = Field(default_factory=list)
    assumptions: List[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _name_non_empty(cls, value: str) -> str:
        return _require_non_empty(value)

    @field_validator("sentinel_values")
    @classmethod
    def _sentinel_values_valid(cls, value: List[Any]) -> List[Any]:
        return _require_sentinel_values(value)


class ReturnsContract(BaseModel):
    model_config = ConfigDict(extra="ignore")

    can_be_nil: Optional[StrictBool] = None
    valid_range: str = ""
    units: str = ""
    format: str = ""
    sentinel_values: List[Any] = Field(default_factory=list)
    assumptions: List[str] = Field(default_factory=list)
    on_error: str = ""

    @field_validator("sentinel_values")
    @classmethod
    def _sentinel_values_valid(cls, value: List[Any]) -> List[Any]:
        return _require_sentinel_values(value)


class StateWriteContract(BaseModel):
    model_config = ConfigDict(extra="ignore")

    data_item: str
    value_shape: str = ""
    can_be_nil: Optional[StrictBool] = None
    units: str = ""
    format: str = ""
    conditions: str = ""

    @field_validator("data_item")
    @classmethod
    def _data_item_non_empty(cls, value: str) -> str:
        return _require_non_empty(value)


class StateReadContract(BaseModel):
    model_config = ConfigDict(extra="ignore")

    data_item: str
    assumes: List[str] = Field(default_factory=list)
    assumes_non_nil: Optional[StrictBool] = False
    units: str = ""
    format: str = ""

    @field_validator("data_item")
    @classmethod
    def _data_item_non_empty(cls, value: str) -> str:
        return _require_non_empty(value)


class ContractModel(BaseModel):
    """The validated shape of one function's contract."""

    model_config = ConfigDict(extra="ignore")

    function: str
    parameters: List[ParameterContract] = Field(default_factory=list)
    returns: ReturnsContract = Field(default_factory=ReturnsContract)
    state_writes: List[StateWriteContract] = Field(default_factory=list)
    state_reads: List[StateReadContract] = Field(default_factory=list)
    error_behavior: Literal[ERROR_BEHAVIORS]  # type: ignore[valid-type]
    threading: str = ""
    side_effects: List[str] = Field(default_factory=list)

    @field_validator("function")
    @classmethod
    def _function_non_empty(cls, value: str) -> str:
        return _require_non_empty(value)


def _format_errors(exc: ValidationError) -> List[str]:
    """Turn a pydantic `ValidationError` into one short message per error, field path first."""
    messages = []
    for error in exc.errors():
        loc = ".".join(str(part) for part in error["loc"])
        messages.append(f"{loc}: {error['msg']}" if loc else error["msg"])
    return messages


def validate_contract(data: Any) -> List[str]:
    """Return error messages for `data`; an empty list means it is a valid contract."""
    if not isinstance(data, dict):
        return ["contract must be a JSON object"]
    try:
        ContractModel.model_validate(data)
    except ValidationError as exc:
        return _format_errors(exc)
    return []


def normalize_contract(data: Dict[str, Any], function: str) -> Dict[str, Any]:
    """
    Return a copy of `data` with `function` set and every optional field present.

    Call this only after `validate_contract` found no errors. It lets Phase 6/7
    code read any field without a `.get(..., default)` guard.
    """
    model = ContractModel.model_validate({**data, "function": function})
    return model.model_dump()
