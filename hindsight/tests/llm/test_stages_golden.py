"""Golden-output regression tests for `hindsight.llm.stages`.

Phase 0 of `docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`: pin `StageSpec.extract_json`
/ `validate_json` behavior for a representative set of recorded LLM responses per
stage, so Phase 1.4 (and later Phase 3) can be diffed against a known-good baseline.

Each case lives under `fixtures/stages/<stage_factory>/<case_name>/`:
  - `input.txt`    — the raw LLM response text.
  - `expected.json` — `{"extracted": <value or null>, "valid": <bool>}`.
    `valid` is only meaningful (and only present) when `extracted` is not null.

As of Phase 1.4, `extract_json` returns the parsed value directly (or `None`)
instead of a JSON string — see `StageSpec.extract_json` in `stages.py`. The
harness below reads that value as-is; before Phase 1.4 it had to `json.loads`
the string `extract_json` used to return. Only the harness changed — the
fixtures (`expected.json`) are untouched.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hindsight.llm import stages

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "stages"

# Factories that take a single `system_prompt` positional argument and produce
# a `StageSpec`. Each is exercised against every case directory under its name.
_STAGE_FACTORIES = {
    "stage_4a_context_collection": stages.stage_4a_context_collection,
    "stage_4b_analysis": stages.stage_4b_analysis,
    "stage_da_diff_context": stages.stage_da_diff_context,
    "stage_tb_trace_analysis": stages.stage_tb_trace_analysis,
    "stage_tc_trace_validator": stages.stage_tc_trace_validator,
    "stage_trivial_filter": stages.stage_trivial_filter,
}


def _discover_cases() -> list[tuple[str, str]]:
    cases: list[tuple[str, str]] = []
    for stage_dir in sorted(FIXTURES_DIR.iterdir()):
        if not stage_dir.is_dir() or stage_dir.name not in _STAGE_FACTORIES:
            continue
        for case_dir in sorted(stage_dir.iterdir()):
            if (case_dir / "input.txt").is_file() and (case_dir / "expected.json").is_file():
                cases.append((stage_dir.name, case_dir.name))
    return cases


_CASES = _discover_cases()


def _extracted_value(stage: stages.StageSpec, input_text: str) -> Any:
    """Return whatever `extract_json` found.

    `StageSpec.extract_json` returns the parsed JSON value directly (or
    `None` when nothing matched the stage's expected shape) — see Phase 1.4
    of the remediation plan. Before that, `extract_json` returned a JSON
    string this harness had to `json.loads` itself; only the harness changed
    when the contract did, not the expected fixtures.
    """
    return stage.extract_json(input_text)


@pytest.mark.parametrize("stage_name,case_name", _CASES, ids=[f"{s}/{c}" for s, c in _CASES])
def test_stage_golden(stage_name: str, case_name: str) -> None:
    case_dir = FIXTURES_DIR / stage_name / case_name
    input_text = (case_dir / "input.txt").read_text(encoding="utf-8")
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))

    stage = _STAGE_FACTORIES[stage_name]("irrelevant system prompt")

    extracted = _extracted_value(stage, input_text)
    assert extracted == expected["extracted"]

    if extracted is not None:
        assert stage.validate_json(extracted) == expected["valid"]


def test_golden_fixture_set_is_not_empty() -> None:
    """Guard against a typo in the discovery glob silently emptying the suite."""
    assert len(_CASES) >= len(_STAGE_FACTORIES) * 3
