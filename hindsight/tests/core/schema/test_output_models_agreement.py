"""`CodeAnalysisResultValidator` and `llm.output_models.Issue` agreement.

Phase 3.2 of `docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`: the new pydantic
`Issue` model (`hindsight/llm/output_models.py`) and the existing hand-written
`CodeAnalysisResultValidator` (`hindsight/core/schema/code_analysis_result_schema.py`)
must agree on which issue dicts are acceptable. `llm` depends on `core`, not
the other way around, so this lives as a shared-fixture test rather than
making either module import the other.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from hindsight.core.schema.code_analysis_result_schema import CodeAnalysisResultValidator
from hindsight.llm.output_models import Issue

_VALID_ISSUES = [
    {"issue": "Use-after-free on evicted entry", "severity": "high", "category": "memory"},
    {"issue": "Division by zero", "severity": "critical", "category": "logicBug"},
    {
        "issue": "Repeated parsing in a loop",
        "severity": "medium",
        "category": "performance",
        "file_path": "src/JSON.swift",
        "function_name": "parseJSON",
    },
]

_INVALID_ISSUES = [
    {},  # no identifying content at all
    {"severity": "high", "category": "memory"},  # no issue, no description
    {"category": "memory"},
]


def _accepts_as_full_result(issue_dict: dict) -> bool:
    result = {
        "file_path": "src/Example.swift",
        "function": "example",
        "checksum": "abc123",
        "results": [issue_dict],
    }
    return CodeAnalysisResultValidator.is_valid_result(result)


def _accepts_as_issue_model(issue_dict: dict) -> bool:
    try:
        Issue.model_validate(issue_dict)
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize("issue_dict", _VALID_ISSUES)
def test_both_accept_a_complete_issue(issue_dict: dict) -> None:
    assert _accepts_as_full_result(issue_dict)
    assert _accepts_as_issue_model(issue_dict)


@pytest.mark.parametrize("issue_dict", _INVALID_ISSUES)
def test_both_reject_an_issue_missing_a_required_field(issue_dict: dict) -> None:
    assert not _accepts_as_full_result(issue_dict)
    assert not _accepts_as_issue_model(issue_dict)
