"""Tests for the unified exception hierarchy (`core.exceptions` + `llm.errors`).

Covers the Phase 8.6 remediation: `llm.errors.LLMError` subclasses
`HindsightError`, the duplicate `core.exceptions` LLM error classes are gone,
and the new `ValidationError` subclasses exist for Phase 3 tool-argument /
stage-output validation.
"""

from __future__ import annotations

import pytest

from hindsight.core.exceptions import (
    HindsightError,
    ValidationError,
    ToolArgumentValidationError,
    StageOutputValidationError,
)
from hindsight.llm.errors import LLMError as AsyncLLMError


def test_async_llm_error_subclasses_hindsight_error():
    assert issubclass(AsyncLLMError, HindsightError)


def test_removed_duplicates_no_longer_importable_from_core_exceptions():
    import hindsight.core.exceptions as core_exceptions

    for name in ("LLMError", "LLMConnectionError", "LLMRateLimitError", "LLMResponseError"):
        assert not hasattr(core_exceptions, name)


def test_except_hindsight_error_catches_client_errors():
    def raise_llm_error():
        raise AsyncLLMError("boom")

    with pytest.raises(HindsightError):
        raise_llm_error()


def test_validation_error_subclasses_hindsight_error():
    assert issubclass(ValidationError, HindsightError)
    assert issubclass(ToolArgumentValidationError, ValidationError)
    assert issubclass(StageOutputValidationError, ValidationError)


def test_tool_argument_validation_error_message_includes_tool_name_and_reason():
    exc = ToolArgumentValidationError("readFile", "missing required field 'path'")
    assert "readFile" in str(exc)
    assert "missing required field 'path'" in str(exc)
    assert exc.tool_name == "readFile"


def test_stage_output_validation_error_message_includes_stage_name_and_reason():
    exc = StageOutputValidationError("codeAnalysis", "expected a list of issues")
    assert "codeAnalysis" in str(exc)
    assert "expected a list of issues" in str(exc)
    assert exc.stage_name == "codeAnalysis"


def test_stage_output_validation_error_without_stage_name():
    exc = StageOutputValidationError()
    assert "Invalid stage output" in str(exc)
