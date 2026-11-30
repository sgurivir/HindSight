"""Tests for `hindsight.llm.output_models`.

Phase 3.2 of `docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`: every model accepts
the Phase 0 golden valid responses (reused from `fixtures/stages/`), the
tolerant wrappers on `IssueList` normalize every shape stages use, and
per-item leniency drops an invalid issue while keeping the rest and counting
the drop.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from hindsight.llm import stages
from hindsight.llm.output_models import (
    BoolVerdict,
    CallPathContext,
    ContextBundle,
    FileSummary,
    Issue,
    IssueList,
    ValidatorVerdict,
    apply_output_model,
    describe_output_model_error,
    parse_issues_leniently,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "stages"


def _golden_valid_cases() -> list[tuple[str, str]]:
    """Every `(stage_factory_name, case_name)` whose fixture is a `valid_*` case."""
    cases: list[tuple[str, str]] = []
    for stage_dir in sorted(FIXTURES_DIR.iterdir()):
        if not stage_dir.is_dir():
            continue
        for case_dir in sorted(stage_dir.iterdir()):
            if case_dir.name.startswith("valid") and (case_dir / "input.txt").is_file():
                cases.append((stage_dir.name, case_dir.name))
    return cases


_STAGE_FACTORIES = {
    "stage_4a_context_collection": (stages.stage_4a_context_collection, ContextBundle),
    "stage_4b_analysis": (stages.stage_4b_analysis, IssueList),
    "stage_da_diff_context": (stages.stage_da_diff_context, ContextBundle),
    "stage_tb_trace_analysis": (stages.stage_tb_trace_analysis, IssueList),
    "stage_tc_trace_validator": (stages.stage_tc_trace_validator, ValidatorVerdict),
    "stage_trivial_filter": (stages.stage_trivial_filter, BoolVerdict),
}

_GOLDEN_VALID_CASES = [c for c in _golden_valid_cases() if c[0] in _STAGE_FACTORIES]


@pytest.mark.parametrize("stage_name,case_name", _GOLDEN_VALID_CASES, ids=[f"{s}/{c}" for s, c in _GOLDEN_VALID_CASES])
def test_output_model_accepts_golden_valid_response(stage_name: str, case_name: str) -> None:
    factory, model = _STAGE_FACTORIES[stage_name]
    stage = factory("irrelevant system prompt")
    input_text = (FIXTURES_DIR / stage_name / case_name / "input.txt").read_text(encoding="utf-8")

    extracted = stage.extract_json(input_text)
    assert extracted is not None
    assert stage.output_model is model

    # Must not raise — this is what IterativeRunner relies on for the
    # success path (and, for IssueList, before the per-item leniency pass).
    model.model_validate(extracted)


def test_golden_fixture_set_is_not_empty() -> None:
    assert len(_GOLDEN_VALID_CASES) >= len(_STAGE_FACTORIES) * 2


# ----------------------------------------------------------------------
# IssueList — tolerant wrapper shapes
# ----------------------------------------------------------------------


_ONE_ISSUE = {"issue": "leak", "severity": "high", "category": "memory"}


@pytest.mark.parametrize(
    "payload",
    [
        [_ONE_ISSUE],
        {"results": [_ONE_ISSUE]},
        {"issues": [_ONE_ISSUE]},
        {"findings": [_ONE_ISSUE]},
        [{"results": [_ONE_ISSUE]}],
        [{"issues": [_ONE_ISSUE]}],
    ],
    ids=["bare_list", "results_key", "issues_key", "findings_key", "array_wrapped_results", "array_wrapped_issues"],
)
def test_issue_list_normalizes_every_tolerant_shape(payload) -> None:
    parsed = IssueList.model_validate(payload)
    assert [i.issue for i in parsed.issues] == ["leak"]


def test_issue_list_empty_list_is_valid() -> None:
    assert IssueList.model_validate([]).issues == []


def test_issue_list_rejects_a_bad_item_strictly() -> None:
    with pytest.raises(ValidationError):
        IssueList.model_validate([_ONE_ISSUE, {"severity": "high"}])  # no issue or description


# ----------------------------------------------------------------------
# Per-item leniency
# ----------------------------------------------------------------------


def test_parse_issues_leniently_drops_invalid_items_and_counts_them(caplog) -> None:
    import logging

    payload = [_ONE_ISSUE, {"severity": "high"}, {"category": "memory"}]
    with caplog.at_level(logging.WARNING, logger="hindsight.llm.output_models"):
        issues, dropped = parse_issues_leniently(payload)

    assert [i.issue for i in issues] == ["leak"]
    assert dropped == 2
    assert sum("Dropping invalid issue" in r.message for r in caplog.records) == 2


def test_parse_issues_leniently_keeps_issues_missing_only_severity_or_category() -> None:
    """Missing `severity` / `category` is tolerated — `AsyncResultSink`
    defaults those later; only a missing `issue` *and* `description` makes
    an item unusable."""
    other = {"issue": "race"}
    issues, dropped = parse_issues_leniently([_ONE_ISSUE, other])
    assert dropped == 0
    assert {i.issue for i in issues} == {"leak", "race"}


def test_apply_output_model_for_issue_list_matches_parse_issues_leniently() -> None:
    payload = {"results": [_ONE_ISSUE, {"severity": "high"}]}
    value, dropped = apply_output_model(IssueList, payload)
    assert value == [_ONE_ISSUE]
    assert dropped == 1


def test_apply_output_model_is_a_no_op_for_non_list_models() -> None:
    value, dropped = apply_output_model(ContextBundle, {"primary_function": {"name": "f"}})
    assert value == {"primary_function": {"name": "f"}}
    assert dropped == 0


# ----------------------------------------------------------------------
# Scalar models
# ----------------------------------------------------------------------


def test_context_bundle_requires_a_function_key() -> None:
    with pytest.raises(ValidationError):
        ContextBundle.model_validate({"note": "nothing useful"})
    ContextBundle.model_validate({"primary_function": {"name": "f"}})
    ContextBundle.model_validate({"changed_functions": []})


def test_call_path_context_requires_call_path() -> None:
    with pytest.raises(ValidationError):
        CallPathContext.model_validate({})
    CallPathContext.model_validate({"call_path": []})


def test_file_summary_requires_string_summary() -> None:
    with pytest.raises(ValidationError):
        FileSummary.model_validate({"summary": 123})
    assert FileSummary.model_validate({"summary": "does a thing"}).summary == "does a thing"


def test_bool_verdict_normalizes_aliases() -> None:
    assert BoolVerdict.model_validate({"result": True}).result is True
    assert BoolVerdict.model_validate({"is_trivial": False}).result is False
    assert BoolVerdict.model_validate({"should_filter": True}).result is True


def test_validator_verdict_defaults() -> None:
    verdict = ValidatorVerdict.model_validate({"valid": True})
    assert verdict.low_confidence is False
    assert verdict.reason is None


# ----------------------------------------------------------------------
# describe_output_model_error
# ----------------------------------------------------------------------


def test_describe_output_model_error_returns_none_for_valid_value() -> None:
    assert describe_output_model_error(ContextBundle, {"primary_function": {}}) is None


def test_describe_output_model_error_reports_missing_function_key() -> None:
    message = describe_output_model_error(ContextBundle, {"note": "nothing useful"})
    assert message is not None
    assert "primary_function" in message and "changed_functions" in message


def test_describe_output_model_error_for_issue_list_is_generic() -> None:
    message = describe_output_model_error(IssueList, "not even json-shaped")
    assert message is not None and "issue" in message.lower()
