"""Stage specifications for the iterative LLM runner.

Every LLM stage in the system (Stage 4a, 4b, Da, Db, Ta, Tb, Tc, Sa, Sb, Sc,
perf A/B, trivial filter, response challenger) is described by a single
`StageSpec`:

    StageSpec(
        name="context_collection",          # for logging / dir naming
        system_prompt=...,                  # caller assembles via PromptBuilder
        max_iterations=20,
        supported_tools=frozenset({...}),
        extract_json=callable[str -> Optional[Any]],
        validate_json=callable[Any -> bool],
        fallback_guidance=callable[Optional[str] -> str],
    )

The factory functions in this module return frozen `StageSpec`s whose
extract/validate/fallback callables match the legacy iterative analyzers
verbatim. Schemas, examples, normalization quirks (e.g. `is_trivial` ->
`result`) — all preserved.

`extract_json` returns the parsed JSON value directly (a dict or list), or
`None` when nothing matching the stage's expected shape was found — not a
JSON string. Callers (`IterativeRunner`, pipeline parsing helpers) use the
value as-is instead of re-parsing it.

Pipelines assemble the spec with the stage-specific system prompt at call
time, then pass it to `IterativeRunner.run()`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, FrozenSet, Optional

from pydantic import BaseModel

from hindsight.core.constants import MAX_TOOL_ITERATIONS
from hindsight.utils.log_util import get_logger

from ..core.prompts.fallback_prompts import (
    FALLBACK_CALL_TREE_CONTEXT,
    FALLBACK_CODE_ISSUES,
    FALLBACK_DIFF_CONTEXT,
    FALLBACK_DIFF_ISSUES,
    FALLBACK_FILE_SUMMARY_RESULT,
    FALLBACK_PERF_CONTEXT,
    FALLBACK_PERF_ISSUES,
    FALLBACK_PRIMARY_FUNCTION,
    FALLBACK_RESPONSE_CHALLENGER_VERDICT,
    FALLBACK_SPINDUMP_CONTEXT,
    FALLBACK_SPINDUMP_ISSUES,
    FALLBACK_SPINDUMP_VALIDATOR,
    FALLBACK_TRACE_CONTEXT,
    FALLBACK_TRACE_ISSUES,
    FALLBACK_TRACE_VALIDATOR,
    FALLBACK_TRIVIAL_VERDICT,
)
from ..core.prompts.prompt_files import fill_placeholders
from .json_extract import find_all_json_arrays, find_all_json_objects
from .output_models import (
    BoolVerdict,
    CallPathContext,
    ContextBundle,
    FileSummary,
    IssueList,
    ValidatorVerdict,
)

logger = get_logger(__name__)


ExtractFn = Callable[[str], Optional[Any]]
ValidateFn = Callable[[Any], bool]
FallbackFn = Callable[[Optional[str]], str]


@dataclass(frozen=True)
class StageSpec:
    """Describes one LLM stage to the iterative runner.

    `supported_tools` is a frozenset of tool names; when empty, the runner
    treats the stage as tools-disabled and won't even look for tool requests.

    `max_iterations` defaults to `MAX_TOOL_ITERATIONS` (20) when unset.

    `output_model`, when set, is a pydantic model from `llm.output_models`
    that `IterativeRunner` uses to turn a shape-validation failure into a
    precise retry message, and — for `IssueList` — to drop individually
    invalid issues instead of failing the whole batch. `None` means the
    stage relies on `validate_json` / `fallback_guidance` alone.
    """

    name: str
    system_prompt: str
    extract_json: ExtractFn
    validate_json: ValidateFn
    fallback_guidance: FallbackFn
    supported_tools: FrozenSet[str] = field(default_factory=frozenset)
    max_iterations: int = MAX_TOOL_ITERATIONS
    output_model: Optional[type[BaseModel]] = None


# Common tool sets used across stages — keep these in sync with the prompts.
FULL_CONTEXT_TOOLS = frozenset({
    "readFile",
    "runTerminalCmd",
    "getSummaryOfFile",
    "inspectDirectoryHierarchy",
    "list_files",
    "getFileContentByLines",
    "getFileContent",
    "checkFileSize",
    "lookup_knowledge",
    "store_knowledge",
})

ANALYSIS_TOOLS = frozenset({
    "readFile",
    "runTerminalCmd",
    "getFileContentByLines",
    "getFileContent",
    "checkFileSize",
    "list_files",
    "lookup_knowledge",
    "store_knowledge",
})

CALL_TREE_TOOLS = frozenset({
    "readFile",
    "getFileContentByLines",
    "getFileContent",
    "checkFileSize",
    "getSummaryOfFile",
    "list_files",
    "inspectDirectoryHierarchy",
    "runTerminalCmd",
    "lookup_knowledge",
    "store_knowledge",
})


# ======================================================================
# Stage 4a — Code analysis context collection (dict with 'primary_function')
# ======================================================================


def stage_4a_context_collection(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    """Context collection for per-function code analysis."""
    return StageSpec(
        name="context_collection",
        system_prompt=system_prompt,
        extract_json=_extract_dict_with_key("primary_function", "ContextCollectionAnalyzer"),
        validate_json=_validate_dict_with_key("primary_function"),
        fallback_guidance=_fallback_primary_function,
        supported_tools=FULL_CONTEXT_TOOLS,
        max_iterations=max_iterations,
        output_model=ContextBundle,
    )


def _fallback_primary_function(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_PRIMARY_FUNCTION, {"reason_block": reason_block})


# ======================================================================
# Stage 4b — Code analysis from context (array of issue dicts)
# ======================================================================


def stage_4b_analysis(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    """Analysis pass that consumes the Stage 4a context bundle."""
    return StageSpec(
        name="analysis",
        system_prompt=system_prompt,
        extract_json=_extract_issue_array("CodeAnalysisAnalyzer"),
        validate_json=_validate_issue_array,
        fallback_guidance=_fallback_code_issues,
        supported_tools=ANALYSIS_TOOLS,
        max_iterations=max_iterations,
        output_model=IssueList,
    )


def _fallback_code_issues(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_CODE_ISSUES, {"reason_block": reason_block})


# ======================================================================
# Stage Da — Diff context collection (dict with 'changed_functions' or 'primary_function')
# ======================================================================


def stage_da_diff_context(system_prompt: str, *, max_iterations: int = 20) -> StageSpec:
    """Diff-mode context collection. Accepts either `changed_functions` or
    `primary_function` keys (legacy `DiffContextAnalyzer` accepts both shapes).
    """
    return StageSpec(
        name="diff_context_collection",
        system_prompt=system_prompt,
        extract_json=_extract_diff_context,
        validate_json=_validate_diff_context,
        fallback_guidance=_fallback_diff_context,
        supported_tools=FULL_CONTEXT_TOOLS,
        max_iterations=max_iterations,
        output_model=ContextBundle,
    )


def _extract_diff_context(content: str) -> Optional[Any]:
    """Mirrors `DiffContextAnalyzer.extract_json` — try changed_functions,
    then primary_function, then any dict, then array-wrapped variants.
    """
    candidates = find_all_json_objects(content)

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict) and "changed_functions" in parsed:
                logger.info("[diff_context] Found bundle with 'changed_functions'")
                return parsed
        except json.JSONDecodeError:
            continue

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict) and "primary_function" in parsed:
                logger.info("[diff_context] Found bundle with 'primary_function'")
                return parsed
        except json.JSONDecodeError:
            continue

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                logger.warning("[diff_context] Falling back to first dict without expected keys")
                return parsed
        except json.JSONDecodeError:
            continue

    for arr in find_all_json_arrays(content):
        try:
            parsed = json.loads(arr)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict) and "changed_functions" in item:
                    logger.warning("[diff_context] Bundle wrapped in array — unwrapping")
                    return item
    return None


def _validate_diff_context(parsed: Any) -> bool:
    if not isinstance(parsed, dict):
        return False
    return "changed_functions" in parsed or "primary_function" in parsed


def _fallback_diff_context(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_DIFF_CONTEXT, {"reason_block": reason_block})


# ======================================================================
# Stage Db — Diff analysis (array of issue dicts)
# ======================================================================


def stage_db_diff_analysis(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    """Diff-mode analysis pass."""
    return StageSpec(
        name="diff_analysis",
        system_prompt=system_prompt,
        extract_json=_extract_issue_array("DiffAnalysisAnalyzer"),
        validate_json=_validate_issue_array,
        fallback_guidance=_fallback_diff_issues,
        supported_tools=ANALYSIS_TOOLS,
        max_iterations=max_iterations,
        output_model=IssueList,
    )


def _fallback_diff_issues(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_DIFF_ISSUES, {"reason_block": reason_block})


# ======================================================================
# Stage Ta — Trace context collection (dict with 'call_path')
# ======================================================================


def stage_ta_trace_context(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    return StageSpec(
        name="trace_context_collection",
        system_prompt=system_prompt,
        extract_json=_extract_dict_with_key("call_path", "TraceContextAnalyzer"),
        validate_json=_validate_dict_with_key("call_path"),
        fallback_guidance=_fallback_trace_context,
        supported_tools=FULL_CONTEXT_TOOLS,
        max_iterations=max_iterations,
        output_model=CallPathContext,
    )


def _fallback_trace_context(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_TRACE_CONTEXT, {"reason_block": reason_block})


# ======================================================================
# Stage Tb — Trace analysis (array of issue dicts)
# ======================================================================


def stage_tb_trace_analysis(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    return StageSpec(
        name="trace_analysis",
        system_prompt=system_prompt,
        extract_json=_extract_issue_array_with_named_keys("TraceAnalysisAnalyzer"),
        validate_json=_validate_issue_array,
        fallback_guidance=_fallback_trace_issues,
        supported_tools=ANALYSIS_TOOLS,
        max_iterations=max_iterations,
        output_model=IssueList,
    )


def _fallback_trace_issues(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_TRACE_ISSUES, {"reason_block": reason_block})


# ======================================================================
# Stage Tc — Trace solution validator (dict with 'valid' bool)
# ======================================================================


def stage_tc_trace_validator(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    return StageSpec(
        name="trace_solution_validator",
        system_prompt=system_prompt,
        extract_json=_extract_validator_verdict,
        validate_json=_validate_validator_verdict,
        fallback_guidance=_fallback_validator,
        supported_tools=ANALYSIS_TOOLS,
        max_iterations=max_iterations,
        output_model=ValidatorVerdict,
    )


def _extract_validator_verdict(content: str) -> Optional[Any]:
    for candidate in find_all_json_objects(content):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict) or "tool" in parsed:
            continue
        if "valid" in parsed and isinstance(parsed.get("valid"), bool):
            logger.info(
                f"[trace_validator] verdict valid={parsed['valid']} "
                f"low_confidence={parsed.get('low_confidence', False)}"
            )
            return parsed
    return None


def _validate_validator_verdict(parsed: Any) -> bool:
    return isinstance(parsed, dict) and isinstance(parsed.get("valid"), bool)


def _fallback_validator(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_TRACE_VALIDATOR, {"reason_block": reason_block})


# ======================================================================
# Stage Sa/Sb/Sc — Spindump per-thread context / analysis / validation
#
# Structurally identical to Ta/Tb/Tc: the extract/validate helpers are shared
# verbatim, only the stage `name` and the fallback text differ. The fallbacks
# are spindump-specific because the model needs different reminders here —
# most threads in a spindump are parked and `[]` is the correct answer.
# ======================================================================


def stage_sa_spindump_context(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    return StageSpec(
        name="spindump_context_collection",
        system_prompt=system_prompt,
        extract_json=_extract_dict_with_key("call_path", "SpindumpContextAnalyzer"),
        validate_json=_validate_dict_with_key("call_path"),
        fallback_guidance=_fallback_spindump_context,
        supported_tools=FULL_CONTEXT_TOOLS,
        max_iterations=max_iterations,
        output_model=CallPathContext,
    )


def _fallback_spindump_context(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_SPINDUMP_CONTEXT, {"reason_block": reason_block})


def stage_sb_spindump_analysis(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    return StageSpec(
        name="spindump_analysis",
        system_prompt=system_prompt,
        extract_json=_extract_issue_array_with_named_keys("SpindumpAnalysisAnalyzer"),
        validate_json=_validate_issue_array,
        fallback_guidance=_fallback_spindump_issues,
        supported_tools=ANALYSIS_TOOLS,
        max_iterations=max_iterations,
        output_model=IssueList,
    )


def _fallback_spindump_issues(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_SPINDUMP_ISSUES, {"reason_block": reason_block})


def stage_sc_spindump_validator(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    return StageSpec(
        name="spindump_solution_validator",
        system_prompt=system_prompt,
        extract_json=_extract_validator_verdict,
        validate_json=_validate_validator_verdict,
        fallback_guidance=_fallback_spindump_validator,
        supported_tools=ANALYSIS_TOOLS,
        max_iterations=max_iterations,
        output_model=ValidatorVerdict,
    )


def _fallback_spindump_validator(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_SPINDUMP_VALIDATOR, {"reason_block": reason_block})


# ======================================================================
# Stage Perf-A — Perf context (dict with 'call_path' or 'functions')
# ======================================================================


def stage_perf_context(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    return StageSpec(
        name="perf_context_collection",
        system_prompt=system_prompt,
        extract_json=_extract_perf_context,
        validate_json=_validate_perf_context,
        fallback_guidance=_fallback_perf_context,
        supported_tools=FULL_CONTEXT_TOOLS,
        max_iterations=max_iterations,
    )


def _extract_perf_context(content: str) -> Optional[Any]:
    for candidate in find_all_json_objects(content):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and ("call_path" in parsed or "functions" in parsed):
            return parsed
    for arr in find_all_json_arrays(content):
        try:
            parsed = json.loads(arr)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict) and ("call_path" in item or "functions" in item):
                    return item
    return None


def _validate_perf_context(parsed: Any) -> bool:
    if not isinstance(parsed, dict):
        return False
    return "functions" in parsed or "call_path" in parsed


def _fallback_perf_context(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_PERF_CONTEXT, {"reason_block": reason_block})


# ======================================================================
# Stage Perf-B — Perf analysis (array of issue dicts)
# ======================================================================


def stage_perf_analysis(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    return StageSpec(
        name="perf_analysis",
        system_prompt=system_prompt,
        extract_json=_extract_issue_array_with_named_keys("PerfAnalysisAnalyzer"),
        validate_json=_validate_issue_array,
        fallback_guidance=_fallback_perf_issues,
        supported_tools=ANALYSIS_TOOLS,
        max_iterations=max_iterations,
        output_model=IssueList,
    )


def _fallback_perf_issues(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_PERF_ISSUES, {"reason_block": reason_block})


# ======================================================================
# Trivial filter (Level 2): dict with 'result' bool
# Response challenger (Level 3): dict with 'result' bool + 'reason'
# ======================================================================


def stage_trivial_filter(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    return StageSpec(
        name="trivial_filter",
        system_prompt=system_prompt,
        extract_json=_extract_bool_verdict(("trivial",), "TrivialFilterAnalyzer"),
        validate_json=_validate_bool_verdict,
        fallback_guidance=_fallback_trivial,
        supported_tools=frozenset(),  # this stage uses no tools
        max_iterations=max_iterations,
        output_model=BoolVerdict,
    )


def stage_response_challenger(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    return StageSpec(
        name="response_challenger",
        system_prompt=system_prompt,
        extract_json=_extract_bool_verdict(("should_filter",), "ResponseChallengerAnalyzer"),
        validate_json=_validate_bool_verdict,
        fallback_guidance=_fallback_response_challenger,
        supported_tools=ANALYSIS_TOOLS,
        max_iterations=max_iterations,
        output_model=BoolVerdict,
    )


def _fallback_trivial(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_TRIVIAL_VERDICT, {"reason_block": reason_block})


def _fallback_response_challenger(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_RESPONSE_CHALLENGER_VERDICT, {"reason_block": reason_block})


# ======================================================================
# File summary (dict with 'summary' key)
# ======================================================================


def stage_file_summary(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    """File / directory summary stage used by `FileOrDirectorySummaryGenerator`.

    Returns `{"summary": "<2-3 line description>"}`. Uses the full context
    toolset so the model can read files, list directories, etc., before
    answering.
    """
    return StageSpec(
        name="file_summary",
        system_prompt=system_prompt,
        extract_json=_extract_dict_with_key("summary", "FileSummary"),
        validate_json=_validate_dict_with_key("summary"),
        fallback_guidance=_fallback_file_summary,
        supported_tools=FULL_CONTEXT_TOOLS,
        max_iterations=max_iterations,
        output_model=FileSummary,
    )


def _fallback_file_summary(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_FILE_SUMMARY_RESULT, {"reason_block": reason_block})


# ======================================================================
# Call-tree-at-once (whole subtree in prompt; produces issues array)
# ======================================================================


def stage_call_tree_code(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    """One-shot call-tree analysis stage for the code analyzer."""
    return StageSpec(
        name="call_tree_analysis",
        system_prompt=system_prompt,
        extract_json=_extract_issue_array("CallTreeAnalyzer"),
        validate_json=_validate_issue_array,
        fallback_guidance=_fallback_code_issues,
        supported_tools=CALL_TREE_TOOLS,
        max_iterations=max_iterations,
        output_model=IssueList,
    )


def stage_call_tree_diff(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    """One-shot call-tree analysis stage for the diff analyzer."""
    return StageSpec(
        name="diff_call_tree_analysis",
        system_prompt=system_prompt,
        extract_json=_extract_issue_array("DiffCallTreeAnalyzer"),
        validate_json=_validate_issue_array,
        fallback_guidance=_fallback_diff_issues,
        supported_tools=CALL_TREE_TOOLS,
        max_iterations=max_iterations,
        output_model=IssueList,
    )


def stage_call_tree_context(system_prompt: str, *, max_iterations: int = MAX_TOOL_ITERATIONS) -> StageSpec:
    """Context-collection stage that precedes call-tree analysis (Step 1).

    The model walks the deterministically-built call tree, retrieves prior
    learnings via `lookup_knowledge`, resolves what the tree omits (data-type
    definitions, constant values, stubbed node bodies, function contracts) with
    the read tools, and records durable, general knowledge via `store_knowledge`.

    Output is a dict with an `additional_context` key — a plain-English
    description of what was gathered. The analysis stage (Step 2) receives
    this prose appended to its prompt under the line "Additional content which
    you may find useful for analysis", on top of the unchanged tree. The stage
    is tool-heavy by design (that is the whole point: warm the knowledge store
    and gather the definitions the tree can't carry), so it uses the full
    context toolset.
    """
    return StageSpec(
        name="call_tree_context_collection",
        system_prompt=system_prompt,
        extract_json=_extract_dict_with_key("additional_context", "CallTreeContextAnalyzer"),
        validate_json=_validate_dict_with_key("additional_context"),
        fallback_guidance=_fallback_call_tree_context,
        supported_tools=FULL_CONTEXT_TOOLS,
        max_iterations=max_iterations,
    )


def _fallback_call_tree_context(reason: Optional[str]) -> str:
    reason_block = f"Why your previous response was rejected: {reason}.\n\n" if reason else ""
    return fill_placeholders(FALLBACK_CALL_TREE_CONTEXT, {"reason_block": reason_block})


# ======================================================================
# Shared extract/validate building blocks
# ======================================================================


def _extract_dict_with_key(required_key: str, who: str) -> ExtractFn:
    """Builder: extract first dict containing `required_key`. Used by stages
    where the bundle has a single distinctive top-level key.
    """

    def extractor(content: str) -> Optional[Any]:
        for candidate in find_all_json_objects(content):
            try:
                parsed = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and required_key in parsed:
                logger.info(f"[{who}] Found dict with '{required_key}'")
                return parsed
        # Try array-wrapped variant.
        for arr in find_all_json_arrays(content):
            try:
                parsed = json.loads(arr)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict) and required_key in item:
                        logger.warning(f"[{who}] Bundle wrapped in array — unwrapping")
                        return item
        return None

    return extractor


def _validate_dict_with_key(required_key: str) -> ValidateFn:
    def validator(parsed: Any) -> bool:
        return isinstance(parsed, dict) and required_key in parsed

    return validator


def _extract_issue_array(who: str) -> ExtractFn:
    """Builder for array-of-issue-dicts extractors.

    Matches the legacy logic: prefer arrays of dicts (largest first); skip
    pure-string arrays (`collection_notes`); for mixed arrays return only the
    dict items; fall back to a dict with `results` key.
    """

    def extractor(content: str) -> Optional[Any]:
        for candidate in find_all_json_arrays(content):
            try:
                parsed = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, list):
                continue
            if len(parsed) == 0:
                logger.info(f"[{who}] Found empty issues array")
                return parsed
            if all(isinstance(item, dict) for item in parsed):
                logger.info(f"[{who}] Found issues array with {len(parsed)} dicts")
                return parsed
            if all(isinstance(item, str) for item in parsed):
                continue  # skip arrays of strings
            dict_items = [item for item in parsed if isinstance(item, dict)]
            if dict_items:
                logger.warning(f"[{who}] Mixed array — extracting {len(dict_items)} dict items")
                return dict_items

        for candidate in find_all_json_objects(content):
            try:
                parsed = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and "results" in parsed and isinstance(parsed["results"], list):
                logger.info(f"[{who}] Found issues in 'results' key of dict")
                return parsed["results"]
        return None

    return extractor


def _extract_issue_array_with_named_keys(who: str) -> ExtractFn:
    """Like `_extract_issue_array` but also recognizes `issues`/`results`/`findings`
    keys on a wrapping dict (used by perf + trace analyzers).
    """
    base = _extract_issue_array(who)

    def extractor(content: str) -> Optional[Any]:
        primary = base(content)
        if primary is not None:
            return primary
        for candidate in find_all_json_objects(content):
            try:
                parsed = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, dict):
                continue
            for key in ("issues", "results", "findings"):
                if key in parsed and isinstance(parsed[key], list):
                    logger.info(f"[{who}] Found issues in '{key}' key")
                    return parsed[key]
        return None

    return extractor


def _validate_issue_array(parsed: Any) -> bool:
    if not isinstance(parsed, list):
        return False
    if len(parsed) == 0:
        return True
    return all(isinstance(item, dict) for item in parsed)


def _extract_bool_verdict(aliases: tuple[str, ...], who: str) -> ExtractFn:
    """Builder: extract dict with `result: bool`, normalizing common aliases
    (`is_trivial`, `trivial`, `should_filter`) to `result`.
    """

    def extractor(content: str) -> Optional[Any]:
        for candidate in find_all_json_objects(content):
            try:
                parsed = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, dict):
                continue
            if "result" in parsed and isinstance(parsed.get("result"), bool):
                logger.info(f"[{who}] verdict result={parsed['result']}")
                return parsed
            if "is_trivial" in parsed and isinstance(parsed.get("is_trivial"), bool):
                parsed["result"] = parsed.pop("is_trivial")
                logger.info(f"[{who}] verdict (is_trivial normalized) result={parsed['result']}")
                return parsed
            for alias in aliases:
                if alias in parsed and isinstance(parsed.get(alias), bool):
                    parsed["result"] = parsed.pop(alias)
                    logger.info(f"[{who}] verdict ('{alias}' normalized) result={parsed['result']}")
                    return parsed
        # Fallback: first item of an array of verdicts.
        for arr in find_all_json_arrays(content):
            try:
                parsed = json.loads(arr)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, list) and parsed:
                first = parsed[0]
                if isinstance(first, dict) and "result" in first:
                    logger.info(f"[{who}] Verdict in array, taking first item")
                    return first
        return None

    return extractor


def _validate_bool_verdict(parsed: Any) -> bool:
    return isinstance(parsed, dict) and isinstance(parsed.get("result"), bool)
