"""Pydantic models for validated LLM stage output.

Phase 3.2 of `docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`: `StageSpec.output_model`
pairs a stage with one of these models. `IterativeRunner` (`llm/iterate.py`) uses
it two ways:

  - On a shape-validation failure (`stage.validate_json` returned `False` for a
    non-`None` extracted value), `describe_output_model_error` runs the value
    through the model and turns the resulting `pydantic.ValidationError` into
    the retry nudge, replacing the generic "didn't match the required schema"
    text with something the LLM can act on.
  - On success, `apply_output_model` lets `IssueList` apply *per-item*
    leniency: instead of failing the whole batch over one malformed issue, it
    keeps the issues that validate and drops (with a `warning` log and a
    count) the ones that don't.

`IssueList` also centralizes the tolerant-wrapper logic every issue-emitting
stage used to duplicate (`results` / `issues` / `findings` keys, a bundle
wrapped in a one-element array) in one `model_validator(mode="before")`,
replacing the per-stage `_extract_issue_array_with_named_keys` /
`_extract_dict_with_key` helpers in `stages.py` for stages that adopt it.
"""

from __future__ import annotations

from typing import Any, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, model_validator

from hindsight.utils.log_util import get_logger

logger = get_logger(__name__)


class Issue(BaseModel):
    """One analysis finding, as an LLM analysis stage reports it.

    Mirrors `core.schema.code_analysis_result_schema.CodeAnalysisIssue`'s
    fields. Stage-specific extras (`function_name`, `line_number`,
    `issueType`, ...) differ across code/diff/trace/perf stages, so they pass
    through unvalidated rather than being enumerated here.

    `severity` and `category` are deliberately optional: `AsyncResultSink`
    (`orchestration/result_sink.py`) already fills sensible defaults for
    whichever of `issue` / `severity` / `category` an LLM response omits,
    mirroring the legacy `code_analyzer.py` post-processing — that tolerance
    is intentional, not a gap this model should close. What makes an item
    genuinely unusable is having neither an `issue` description nor a
    `description` to fall back to; that's the one thing per-item leniency
    drops.
    """

    model_config = ConfigDict(extra="allow")

    issue: Optional[str] = None
    severity: Optional[str] = None
    category: Optional[str] = None
    description: Optional[str] = None

    @model_validator(mode="after")
    def _require_identifying_content(self) -> "Issue":
        if not self.issue and not self.description:
            raise ValueError("must contain 'issue' or 'description'")
        return self


def _unwrap_issue_payload(data: Any) -> list[Any]:
    """Pull the list of candidate issue items out of whatever shape the LLM used.

    Accepts a bare list, a dict wrapping the list under `results` / `issues` /
    `findings`, or either of those wrapped again in a one-element array.
    Anything else yields an empty list (no candidates to validate).
    """
    if isinstance(data, dict):
        for key in ("results", "issues", "findings"):
            value = data.get(key)
            if isinstance(value, list):
                return value
        return [data]
    if isinstance(data, list):
        if len(data) == 1 and isinstance(data[0], dict):
            inner = _unwrap_issue_payload(data[0])
            if inner != [data[0]]:
                return inner
        return data
    return []


class IssueList(BaseModel):
    """A list of `Issue`s, tolerant of the shapes different stages wrap it in.

    `IssueList.model_validate(data)` is strict: every item must be a valid
    `Issue`, or the whole thing fails with a `ValidationError` (used to build
    a retry nudge). Pipelines that want per-item leniency — keep the good
    issues, drop and log the bad ones — call `parse_issues_leniently` instead.
    """

    model_config = ConfigDict(extra="forbid")

    issues: list[Issue] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _unwrap(cls, data: Any) -> Any:
        return {"issues": _unwrap_issue_payload(data)}


def parse_issues_leniently(data: Any) -> tuple[list[Issue], int]:
    """Validate `data` into `Issue`s, dropping individually invalid items.

    Returns `(issues, dropped_count)`. Every dropped item is logged at
    `warning` with the reason. Used for the stage's final answer, where one
    malformed issue shouldn't force a whole-batch retry.
    """
    issues: list[Issue] = []
    dropped = 0
    for item in _unwrap_issue_payload(data):
        try:
            issues.append(Issue.model_validate(item))
        except ValidationError as exc:
            dropped += 1
            logger.warning(f"Dropping invalid issue ({_describe_validation_error(exc)}): {item!r}")
    return issues, dropped


class ContextBundle(BaseModel):
    """Context-collection output keyed by `primary_function` (single-function
    stages: code Stage 4a, diff Stage Da) or `changed_functions` (diff
    Stage Da's multi-function shape). At least one must be present.
    """

    model_config = ConfigDict(extra="allow")

    primary_function: Optional[Any] = None
    changed_functions: Optional[Any] = None

    @model_validator(mode="after")
    def _require_a_function_key(self) -> "ContextBundle":
        if self.primary_function is None and self.changed_functions is None:
            raise ValueError("must contain 'primary_function' or 'changed_functions'")
        return self


class CallPathContext(BaseModel):
    """Context-collection output for trace / spindump stages: a `call_path`."""

    model_config = ConfigDict(extra="allow")

    call_path: Any


class FileSummary(BaseModel):
    """Output of the file / directory summary stage: a short prose `summary`."""

    model_config = ConfigDict(extra="allow")

    summary: str


class BoolVerdict(BaseModel):
    """A boolean verdict dict, normalizing the per-stage aliases for the
    result field (`is_trivial`, `should_filter`) to `result`.
    """

    model_config = ConfigDict(extra="allow")

    result: bool = Field(validation_alias=AliasChoices("result", "is_trivial", "should_filter"))


class ValidatorVerdict(BaseModel):
    """Trace / spindump solution-validator verdict."""

    model_config = ConfigDict(extra="allow")

    valid: bool
    low_confidence: bool = False
    reason: Optional[str] = None


def _describe_validation_error(exc: ValidationError) -> str:
    """Render a pydantic `ValidationError` as a short, LLM-readable message."""
    parts: list[str] = []
    for error in exc.errors():
        loc = ".".join(str(p) for p in error["loc"]) or "value"
        parts.append(f"{loc}: {error['msg']}")
    return "; ".join(parts) if parts else str(exc)


def describe_output_model_error(model: type[BaseModel], value: Any) -> Optional[str]:
    """Validate `value` against `model`; return a readable pydantic error, or
    `None` if the model actually accepts it.

    `IssueList` is deliberately not special-cased here: by the time a stage's
    `validate_json` has rejected a value, `IssueList`'s tolerant unwrapping
    can't recover a meaningful list from it either, so a plain message is
    enough — `apply_output_model` is where `IssueList` does its real work.
    """
    if model is IssueList:
        return "expected a JSON array of issue objects (optionally wrapped in a 'results', 'issues', or 'findings' key)"
    try:
        model.model_validate(value)
    except ValidationError as exc:
        return _describe_validation_error(exc)
    return None


def apply_output_model(model: type[BaseModel], value: Any) -> tuple[Any, int]:
    """Post-process an already shape-valid stage value through `model`.

    `IssueList` applies per-item leniency and returns the surviving issues as
    plain dicts, plus how many were dropped. Every other model is returned
    unchanged — their stage-specific `validate_json` is already precise
    enough that the model's job is limited to the retry-error path.
    """
    if model is IssueList:
        issues, dropped = parse_issues_leniently(value)
        return [issue.model_dump(exclude_none=True) for issue in issues], dropped
    return value, 0
