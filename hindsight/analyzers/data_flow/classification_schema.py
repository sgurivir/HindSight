"""
Pydantic schemas for the single-function fallback answers of the sink and
external-input classifiers (`sink_analyzer.py`, `external_input_analyzer.py`).

The batched classification response (a JSON array keyed by UUID) has its own
parser; these models are only for the one JSON object a single-function
`run_tool_conversation` ends with.
"""

from typing import Any, List

from pydantic import BaseModel, ConfigDict, StrictBool, field_validator, model_validator


class SinkClassification(BaseModel):
    """`{"is_sink": bool, "reason": str, "category": str}`."""

    model_config = ConfigDict(extra="ignore")

    is_sink: StrictBool
    reason: str
    category: str = "none"

    @field_validator("category", mode="before")
    @classmethod
    def _stringify(cls, value: Any) -> str:
        return "none" if value is None else str(value)


class ExternalInputClassification(BaseModel):
    """`{"ext_input": bool, "reason": str, "tainted_parameters": [str, ...]}`."""

    model_config = ConfigDict(extra="ignore")

    ext_input: StrictBool
    reason: str
    tainted_parameters: List[str] = []

    @field_validator("tainted_parameters", mode="before")
    @classmethod
    def _coerce_list(cls, value: Any) -> List[str]:
        if not isinstance(value, list):
            return []
        return [str(item) for item in value if str(item).strip()]

    @model_validator(mode="after")
    def _clear_when_not_external(self) -> "ExternalInputClassification":
        """A non-source never keeps tainted parameters."""
        if not self.ext_input:
            self.tainted_parameters = []
        return self
