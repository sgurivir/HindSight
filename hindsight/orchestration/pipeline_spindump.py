"""Spindump analysis pipeline — per-thread Stage Sa → Sb → Sc.

Close structural mirror of `pipeline_trace.py`. A spindump work unit is one
**thread** of one selected process — the whole frame tree with sample counts
preserved, which is how an engineer reads a spindump: the LLM sees where
samples branch and picks the hot subtree itself.

    Stage Sa — `stage_sa_spindump_context`   → context bundle (dict)
    Stage Sb — `stage_sb_spindump_analysis`  → list of spindump issues
    Stage Sc — `stage_sc_spindump_validator` → per-issue verdict (kept /
                                               rejected / kept-with-low-confidence)

Finding nothing on a given thread is an expected, non-error outcome — most
threads in a spindump are parked in `mach_msg_overwrite`, and Stage Sb is
instructed to return `[]` rather than invent findings.

Like `TracePipeline`, this pipeline does NOT publish results itself: the
runner owns the publisher and passes an async `publish_callback`, plus an
optional `cache_check_callback` so already-analyzed threads short-circuit
before any LLM call.

Events reuse the existing types with `pipeline="spindump"`; the
`function_name` slot carries the `spindump_id`
(`spindump_abm-helper_0xcb3`).
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from hindsight.llm import (
    IterativeRunner,
    bounded_gather,
    coerce_outcome_value,
    stage_sa_spindump_context,
    stage_sb_spindump_analysis,
    stage_sc_spindump_validator,
)
from hindsight.utils.log_util import get_logger

from .events import (
    FunctionCompleteEvent,
    FunctionFailedEvent,
    FunctionStartEvent,
    RunCompletedEvent,
    RunFailedEvent,
    RunStartedEvent,
)
from .prior_knowledge import format_prior_knowledge_for_functions
from .session import AnalysisSession

logger = get_logger(__name__)


TokenCallback = Callable[[int, int], None]

PIPELINE_NAME = "spindump"

# The four categories the Sb prompt offers, and the only ones the shared
# `CategoryBasedFilter` is widened to allow for spindump runs (see
# `SpindumpAnalyzer._initialize_unified_issue_filter`).
SPINDUMP_CATEGORIES = frozenset(
    {"performance", "memoryManagement", "concurrency", "resourceManagement"}
)

# Every Sb finding is a spindump performance finding by construction, so a
# missing or off-vocabulary `category` carries no filtering signal — it is a
# formatting miss. Without this normalization the Level 1 category filter
# drops such a finding before it ever reaches the report, which reads as
# "the analysis found nothing".
DEFAULT_SPINDUMP_CATEGORY = "performance"

# Case/separator-insensitive aliases → canonical category. Keys are compared
# after lowercasing and stripping `_`, `-` and spaces.
_CATEGORY_ALIASES: Dict[str, str] = {
    "performance": "performance",
    "perf": "performance",
    "speed": "performance",
    "cpu": "performance",
    "ipc": "performance",
    "polling": "performance",
    "memorymanagement": "memoryManagement",
    "memory": "memoryManagement",
    "leak": "memoryManagement",
    "allocation": "memoryManagement",
    "concurrency": "concurrency",
    "threading": "concurrency",
    "mainthreadblocking": "concurrency",
    "blocking": "concurrency",
    "lockcontention": "concurrency",
    "contention": "concurrency",
    "priority": "concurrency",
    "priorityinversion": "concurrency",
    "deadlock": "concurrency",
    "resourcemanagement": "resourceManagement",
    "resource": "resourceManagement",
    "wakeups": "resourceManagement",
    "io": "resourceManagement",
    "filesystem": "resourceManagement",
    "power": "resourceManagement",
}


def _canonical_key(value: str) -> str:
    return value.strip().lower().replace("_", "").replace("-", "").replace(" ", "")


def normalize_spindump_category(
    category: Optional[Any],
    *,
    issue_type: Optional[Any] = None,
    spindump_id: str = "",
) -> str:
    """Map an Sb-reported `category` onto the four allowed spindump categories.

    The model is told to pick one of `performance | memoryManagement |
    concurrency | resourceManagement`, but it does drop the field or use a
    near-miss spelling (`memory`, `main-thread-blocking`, `perf`). Because
    every one of the four is allow-listed for spindump runs, an unrecognized
    value carries no filtering signal — it only causes the Level 1 category
    filter to discard a real finding. So: exact match wins, then an alias on
    `category`, then an alias on `issueType`, then `performance`.

    Substitutions are logged so a prompt/schema drift shows up in the run log
    instead of silently reshaping results.
    """
    raw = category.strip() if isinstance(category, str) else ""
    if raw in SPINDUMP_CATEGORIES:
        return raw

    prefix = f"[{spindump_id}] " if spindump_id else ""

    for source, label in ((raw, "category"), (issue_type, "issueType")):
        if not isinstance(source, str) or not source.strip():
            continue
        mapped = _CATEGORY_ALIASES.get(_canonical_key(source))
        if mapped:
            logger.info(
                f"{prefix}Normalized {label} {source!r} → category {mapped!r} "
                "(Sb returned a non-canonical category)"
            )
            return mapped

    logger.info(
        f"{prefix}Sb issue had category {category!r} (issueType={issue_type!r}) which is "
        f"not one of {sorted(SPINDUMP_CATEGORIES)}; defaulting to "
        f"{DEFAULT_SPINDUMP_CATEGORY!r} so the Level 1 filter does not drop it"
    )
    return DEFAULT_SPINDUMP_CATEGORY


@dataclass(frozen=True)
class SpindumpWork:
    """One thread work item built by the spindump runner.

    `signature_text` is the canonical one-frame-per-line text used as the
    `AnalyzedRecordsRegistry` cache key and as the report's `Callstack`
    field. `prompt_content` is the rendered frame tree Stage Sa consumes.
    `resolved_files` and `symbol_hints` come from the deterministic
    frame→file resolver — resolved paths go in the prompt's "Known File
    Paths" block, unmatched symbols become explicit grep seeds.
    """

    process_name: str
    pid: int
    thread_id: str
    thread_label: str  # thread name or dispatch queue, for progress display
    prompt_content: str
    callstack_data: Optional[Dict[str, Any]]
    symbol_hints: Tuple[str, ...]
    signature_text: str
    spindump_id: str  # "spindump_abm-helper_0xcb3"
    resolved_files: Tuple[str, ...] = ()
    unresolved_identifiers: Tuple[str, ...] = ()
    sample_count: int = 0

    @property
    def display_file_path(self) -> str:
        """Best-effort path for the FunctionStartEvent display.

        The first resolved repo file when there is one; otherwise the
        process/thread label, which is what actually identifies the work
        unit to someone watching the run.
        """
        if self.resolved_files:
            return self.resolved_files[0]
        return f"{self.process_name}[{self.pid}]:{self.thread_label}"

    def frame_identities(self) -> List[Tuple[str, Optional[str], Optional[str]]]:
        """`(function_name, file_path, checksum)` triples for prior-knowledge
        hydration. File path and checksum are unknown for spindump frames."""
        return [(symbol, None, None) for symbol in self.symbol_hints]


@dataclass(frozen=True)
class SpindumpRunSummary:
    """Result of a `SpindumpPipeline.analyze_threads()` call."""

    pipeline: str = PIPELINE_NAME
    selected: int = 0
    successful: int = 0
    failed: int = 0
    cached: int = 0
    duration_seconds: float = 0.0
    error: Optional[str] = None


@dataclass
class _MutableCounts:
    successful: int = 0
    failed: int = 0
    cached: int = 0


# `publish_callback(work, issues) -> True` on successful publish, False on
# failure. Awaited; expected to do any sync work via `to_thread`.
PublishCallback = Callable[[SpindumpWork, List[Dict[str, Any]]], Awaitable[bool]]

# `cache_check_callback(work) -> True` if the thread has already been
# analyzed (cache hit). Awaited; expected to acquire any needed sync locks.
CacheCheckCallback = Callable[[SpindumpWork], Awaitable[bool]]


@dataclass
class SpindumpPipeline:
    """Per-thread spindump analysis driver.

    One `SpindumpPipeline` per `AnalysisSession` per run. Callbacks are
    injected by the runner so the pipeline stays decoupled from the sync
    publisher / registry.
    """

    session: AnalysisSession
    publish_callback: Optional[PublishCallback] = None
    cache_check_callback: Optional[CacheCheckCallback] = None
    token_callback: Optional[TokenCallback] = None

    # ------------------------------------------------------------------
    # Public API — single thread
    # ------------------------------------------------------------------

    async def analyze_thread(self, work: SpindumpWork) -> Optional[List[Dict[str, Any]]]:
        """Run Sa → Sb → Sc for one thread.

        Returns the validated issues list (each annotated with `spindump_id`
        and `Callstack`), an empty list when the LLM is confident the thread
        is blameless, or None when Stage Sa or Sb fails irrecoverably. Sc
        failures are non-fatal — issues fall through with a low-confidence
        annotation.
        """
        bundle = await self._run_stage_sa(work)
        if bundle is None:
            logger.warning(
                f"[{work.spindump_id}] Stage Sa returned no bundle; skipping Sb"
            )
            return None

        issues = await self._run_stage_sb(bundle, work)
        if issues is None:
            return None

        if issues:
            issues = await self._validate_solutions(issues, bundle, work)

        return self._annotate_issues(issues, work)

    # ------------------------------------------------------------------
    # Public API — full run
    # ------------------------------------------------------------------

    async def analyze_threads(self, work: List[SpindumpWork]) -> SpindumpRunSummary:
        """Fan out across every thread with `bounded_gather`.

        Per-thread failures emit `FunctionFailedEvent` and contribute to the
        `failed` count but do not abort the run.
        """
        t0 = time.monotonic()
        counts = _MutableCounts()
        selected = len(work)

        try:
            await self.session.emit(
                RunStartedEvent(pipeline=PIPELINE_NAME, total_units=selected)
            )

            if selected == 0:
                return await self._finalize_ok(t0, counts, selected)

            indexed = list(enumerate(work, 1))

            async def _do_one(item: Tuple[int, SpindumpWork]) -> None:
                idx, w = item
                await self._process_thread(w, idx=idx, total=selected, counts=counts)

            await bounded_gather(
                indexed,
                _do_one,
                max_concurrency=self.session.ctx.max_workers,
                rate_limiter=self.session.rate_limiter,
            )

            return await self._finalize_ok(t0, counts, selected)

        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — outer guard
            error_msg = f"{type(exc).__name__}: {exc}"
            logger.exception(f"SpindumpPipeline.analyze_threads crashed: {error_msg}")
            return await self._finalize_failed(t0, counts, selected, error_msg)

    # ------------------------------------------------------------------
    # Per-thread unit
    # ------------------------------------------------------------------

    async def _process_thread(
        self,
        work: SpindumpWork,
        *,
        idx: int,
        total: int,
        counts: _MutableCounts,
    ) -> None:
        display_path = work.display_file_path

        logger.info(f"Analyzing [{idx}/{total}] {work.spindump_id} ({display_path})")

        await self.session.emit(
            FunctionStartEvent(
                pipeline=PIPELINE_NAME,
                function_name=work.spindump_id,
                file_path=display_path,
                index=idx,
                total=total,
            )
        )
        t0 = time.monotonic()

        if self.cache_check_callback is not None:
            try:
                if await self.cache_check_callback(work):
                    counts.cached += 1
                    await self.session.emit(
                        FunctionCompleteEvent(
                            pipeline=PIPELINE_NAME,
                            function_name=work.spindump_id,
                            file_path=display_path,
                            issues=[],
                            duration_seconds=time.monotonic() - t0,
                            cached=True,
                            index=idx,
                            total=total,
                        )
                    )
                    return
            except Exception as exc:  # noqa: BLE001 — cache check must not fail the run
                logger.warning(
                    f"[{work.spindump_id}] cache_check raised: {exc} — "
                    "continuing with full analysis"
                )

        try:
            issues = await self.analyze_thread(work)
        except Exception as exc:  # noqa: BLE001 — per-thread isolation
            logger.exception(f"[{work.spindump_id}] analyze_thread raised: {exc}")
            issues = None

        if issues is None:
            counts.failed += 1
            await self.session.emit(
                FunctionFailedEvent(
                    pipeline=PIPELINE_NAME,
                    function_name=work.spindump_id,
                    file_path=display_path,
                    error="Stage Sa or Sb produced no usable result",
                    stage="analyze_thread",
                )
            )
            return

        if self.publish_callback is not None:
            try:
                ok = await self.publish_callback(work, issues)
            except Exception as exc:  # noqa: BLE001 — per-thread isolation
                logger.exception(f"[{work.spindump_id}] publish_callback raised: {exc}")
                ok = False
            if not ok:
                counts.failed += 1
                await self.session.emit(
                    FunctionFailedEvent(
                        pipeline=PIPELINE_NAME,
                        function_name=work.spindump_id,
                        file_path=display_path,
                        error="publish failed",
                        stage="publish",
                    )
                )
                return

        counts.successful += 1
        await self.session.emit(
            FunctionCompleteEvent(
                pipeline=PIPELINE_NAME,
                function_name=work.spindump_id,
                file_path=display_path,
                issues=issues,
                duration_seconds=time.monotonic() - t0,
                cached=False,
                index=idx,
                total=total,
            )
        )

    # ------------------------------------------------------------------
    # Stage Sa — context collection
    # ------------------------------------------------------------------

    async def _run_stage_sa(self, work: SpindumpWork) -> Optional[Dict[str, Any]]:
        try:
            system_prompt = await asyncio.to_thread(
                self._load_prompt_file, "spindumpContextCollectionProcess.md"
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[{work.spindump_id}] Stage Sa prompt load failed: {exc}")
            return None
        if not system_prompt:
            logger.error(f"[{work.spindump_id}] Stage Sa prompt is empty — cannot run")
            return None

        system_prompt = self._hydrate_with_prior_knowledge(system_prompt, work)
        user_prompt = self._build_stage_sa_user_prompt(work)

        runner = IterativeRunner(
            self.session.llm, conversation_logger=self.session.conversation_logger
        )
        outcome = await runner.run(
            stage_sa_spindump_context(system_prompt),
            user_prompt=user_prompt,
            tools=self.session.tools,
            context_info=f"spindump_context:{work.spindump_id}",
            token_callback=self._token_usage_relay(),
        )

        if outcome.error or outcome.value is None:
            logger.warning(
                f"[{work.spindump_id}] Stage Sa failed "
                f"(error={outcome.error}, iterations={outcome.iterations})"
            )
            return None

        try:
            bundle = coerce_outcome_value(outcome.value)
        except json.JSONDecodeError as exc:
            logger.warning(f"[{work.spindump_id}] Stage Sa JSON decode failed: {exc}")
            return None

        if isinstance(bundle, list):
            candidate = next(
                (b for b in bundle if isinstance(b, dict) and "call_path" in b), None
            )
            if candidate is None:
                logger.warning(
                    f"[{work.spindump_id}] Stage Sa returned a list with no valid bundle"
                )
                return None
            bundle = candidate

        if not isinstance(bundle, dict):
            logger.warning(
                f"[{work.spindump_id}] Stage Sa returned non-dict type "
                f"{type(bundle).__name__}"
            )
            return None

        return bundle

    # ------------------------------------------------------------------
    # Stage Sb — performance analysis
    # ------------------------------------------------------------------

    async def _run_stage_sb(
        self,
        bundle: Dict[str, Any],
        work: SpindumpWork,
    ) -> Optional[List[Dict[str, Any]]]:
        try:
            system_prompt = await asyncio.to_thread(
                self._load_prompt_file, "spindumpAnalysisProcess.md"
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[{work.spindump_id}] Stage Sb prompt load failed: {exc}")
            return None
        if not system_prompt:
            logger.error(f"[{work.spindump_id}] Stage Sb prompt is empty — cannot run")
            return None

        system_prompt = self._hydrate_with_prior_knowledge(system_prompt, work)

        user_prompt = (
            "## Context Bundle\n\n"
            "Analyze the following pre-collected context for speed / performance "
            "improvement opportunities:\n\n"
            f"```json\n{json.dumps(bundle, indent=2, ensure_ascii=False)}\n```\n\n"
            "## Original thread\n\n"
            "======\n"
            f"{work.prompt_content}"
            "\n======\n"
        )

        runner = IterativeRunner(
            self.session.llm, conversation_logger=self.session.conversation_logger
        )
        outcome = await runner.run(
            stage_sb_spindump_analysis(system_prompt),
            user_prompt=user_prompt,
            tools=self.session.tools,
            context_info=f"spindump_analysis:{work.spindump_id}",
            token_callback=self._token_usage_relay(),
        )

        if outcome.error or outcome.value is None:
            logger.warning(
                f"[{work.spindump_id}] Stage Sb failed "
                f"(error={outcome.error}, iterations={outcome.iterations})"
            )
            return None

        try:
            issues = coerce_outcome_value(outcome.value)
        except json.JSONDecodeError as exc:
            logger.warning(f"[{work.spindump_id}] Stage Sb JSON decode failed: {exc}")
            return None

        if isinstance(issues, dict):
            if "results" in issues and isinstance(issues["results"], list):
                issues = issues["results"]
            else:
                issues = [issues]

        if not isinstance(issues, list):
            logger.warning(
                f"[{work.spindump_id}] Stage Sb expected list, got "
                f"{type(issues).__name__}"
            )
            return None

        return [i for i in issues if isinstance(i, dict)]

    # ------------------------------------------------------------------
    # Stage Sc — solution validation
    # ------------------------------------------------------------------

    async def _validate_solutions(
        self,
        issues: List[Dict[str, Any]],
        bundle: Dict[str, Any],
        work: SpindumpWork,
    ) -> List[Dict[str, Any]]:
        """Validate each issue's solution. Conservative defaults: any error
        keeps the issue with a `validation.low_confidence=True` annotation so
        a flaky validator can't silently drop real findings.
        """
        try:
            system_prompt = await asyncio.to_thread(
                self._load_prompt_file, "spindumpSolutionValidator.md"
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                f"[{work.spindump_id}] Stage Sc prompt load failed ({exc}); "
                "skipping validation"
            )
            return issues
        if not system_prompt:
            logger.warning(
                f"[{work.spindump_id}] Stage Sc prompt is empty; skipping validation"
            )
            return issues

        validated: List[Dict[str, Any]] = []
        dropped = 0
        for idx, issue in enumerate(issues, 1):
            kept = await self._validate_one_issue(issue, bundle, system_prompt, work, idx)
            if kept is None:
                dropped += 1
            else:
                validated.append(kept)

        logger.info(
            f"[{work.spindump_id}] Stage Sc: kept {len(validated)}/{len(issues)} "
            f"(dropped={dropped})"
        )
        return validated

    async def _validate_one_issue(
        self,
        issue: Dict[str, Any],
        bundle: Dict[str, Any],
        system_prompt: str,
        work: SpindumpWork,
        issue_index: int,
    ) -> Optional[Dict[str, Any]]:
        """Returns the (possibly annotated) issue to keep, or None to drop."""
        function_name = (
            issue.get("functionName") or issue.get("function_name") or "unknown"
        )

        user_prompt = (
            "## Issue to Validate\n\n"
            f"```json\n{json.dumps(issue, indent=2, ensure_ascii=False)}\n```\n\n"
            "## Full Context Bundle\n\n"
            "The following is the same pre-collected context the analyzer used. "
            "If something you need is missing, use the tools described in the "
            "system prompt.\n\n"
            f"```json\n{json.dumps(bundle, indent=2, ensure_ascii=False)}\n```\n\n"
            "## Original thread\n\n"
            "======\n"
            f"{work.prompt_content}"
            "\n======\n"
        )

        runner = IterativeRunner(
            self.session.llm, conversation_logger=self.session.conversation_logger
        )
        try:
            outcome = await runner.run(
                stage_sc_spindump_validator(system_prompt),
                user_prompt=user_prompt,
                tools=self.session.tools,
                context_info=f"spindump_validate:{work.spindump_id}:{function_name}",
                token_callback=self._token_usage_relay(),
            )
        except Exception as exc:  # noqa: BLE001 — validator must not crash the thread
            logger.warning(
                f"[{work.spindump_id}] Sc #{issue_index} ({function_name}) crashed: "
                f"{exc}; keeping issue with low_confidence"
            )
            return self._annotate_low_confidence(
                issue, f"Validator raised exception: {exc}"
            )

        if outcome.error or outcome.value is None:
            logger.warning(
                f"[{work.spindump_id}] Sc #{issue_index} ({function_name}) returned no "
                f"parseable output (error={outcome.error}); keeping with low_confidence"
            )
            return self._annotate_low_confidence(
                issue, "Validator returned no parseable output."
            )

        try:
            verdict = coerce_outcome_value(outcome.value)
        except json.JSONDecodeError as exc:
            logger.warning(
                f"[{work.spindump_id}] Sc #{issue_index} ({function_name}) unparseable "
                f"verdict: {exc}; keeping with low_confidence"
            )
            return self._annotate_low_confidence(
                issue, f"Validator produced unparseable output: {exc}"
            )

        is_valid = verdict.get("valid", True) if isinstance(verdict, dict) else True
        low_confidence = bool(
            isinstance(verdict, dict) and verdict.get("low_confidence", False)
        )
        reason = (verdict or {}).get("reason", "") if isinstance(verdict, dict) else ""

        if not is_valid and not low_confidence:
            logger.info(
                f"[{work.spindump_id}] Sc #{issue_index} ({function_name}): "
                f"REJECTED — {reason[:200]}"
            )
            return None

        if low_confidence:
            annotated = dict(issue)
            annotated["validation"] = {
                "low_confidence": True,
                "valid": is_valid,
                "reason": reason,
            }
            return annotated

        return issue

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _hydrate_with_prior_knowledge(
        self, system_prompt: str, work: SpindumpWork
    ) -> str:
        """Append prior `'spindump'` learnings for every symbol in the thread.

        Hundreds of threads across a spindump repeatedly cross the same
        frames; once Sa has characterized one, every later thread through it
        reads the stored summary instead of re-grepping and re-reading source.
        """
        prior_block = format_prior_knowledge_for_functions(
            self.session.knowledge_store,
            subject="spindump",
            functions=work.frame_identities(),
        )
        if prior_block:
            return f"{system_prompt}\n\n{prior_block}"
        return system_prompt

    @staticmethod
    def _build_stage_sa_user_prompt(work: SpindumpWork) -> str:
        parts = [
            "## Spindump Thread\n\n",
            "Collect context for the following sampled thread:\n\n",
            "======\n",
            work.prompt_content,
            "\n======\n",
        ]
        valid_paths = [p for p in work.resolved_files if p and p.strip()]
        if valid_paths:
            parts.append("\n## Known File Paths\n\n")
            parts.append(
                "These repository files were resolved from symbols in the thread:\n\n"
            )
            parts.extend(f"- {path}\n" for path in valid_paths)
            parts.append("\n")
        unresolved = [i for i in work.unresolved_identifiers if i and i.strip()]
        if unresolved:
            parts.append("\n## Symbols with no file match — grep for these\n\n")
            parts.append(
                "These identifiers came from non-system frames but have no matching "
                "file in the repository index. Grep for them before concluding they "
                "are not repo code:\n\n"
            )
            parts.extend(f"- {name}\n" for name in unresolved)
            parts.append("\n")
        return "".join(parts)

    @staticmethod
    def _annotate_low_confidence(
        issue: Dict[str, Any],
        reason: str,
    ) -> Dict[str, Any]:
        annotated = dict(issue)
        annotated["validation"] = {
            "low_confidence": True,
            "reason": reason,
        }
        return annotated

    @staticmethod
    def _annotate_issues(
        issues: List[Dict[str, Any]],
        work: SpindumpWork,
    ) -> List[Dict[str, Any]]:
        """Stamp every issue with the spindump id, thread identity, and the
        callstack signature so the report generator (and downstream dedupe)
        can group issues by thread without consulting the publisher state.

        Also normalizes `category` — see `normalize_spindump_category`. An
        un-normalized category is a silent data-loss bug: the Level 1 filter
        drops the finding and the run reports zero improvements.
        """
        out: List[Dict[str, Any]] = []
        for issue in issues:
            if not isinstance(issue, dict):
                continue
            issue["category"] = normalize_spindump_category(
                issue.get("category"),
                issue_type=issue.get("issueType") or issue.get("issue_type"),
                spindump_id=work.spindump_id,
            )
            issue.setdefault("spindump_id", work.spindump_id)
            issue.setdefault("process_name", work.process_name)
            issue.setdefault("pid", work.pid)
            issue.setdefault("thread_id", work.thread_id)
            issue.setdefault("thread_label", work.thread_label)
            issue.setdefault("sample_count", work.sample_count)
            if work.signature_text:
                issue.setdefault("Callstack", work.signature_text)
            if work.callstack_data and "original_callstack" not in issue:
                issue["original_callstack"] = work.callstack_data
            out.append(issue)
        return out

    @staticmethod
    def _load_prompt_file(filename: str) -> str:
        """Load a prompt markdown file from `hindsight/core/prompts/`."""
        from ..core.prompts.prompt_files import read_prompt_file

        try:
            return read_prompt_file(filename)
        except FileNotFoundError:
            logger.error(f"Prompt file not found: {filename}")
            return ""

    def _token_usage_relay(self) -> Optional[Callable[[Any, int], None]]:
        if self.token_callback is None:
            return None
        forward = self.token_callback

        def _relay(response: Any, _iteration: int) -> None:
            try:
                forward(response.input_tokens, response.output_tokens)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"token_callback raised: {exc}")

        return _relay

    # ------------------------------------------------------------------
    # Summary builders
    # ------------------------------------------------------------------

    async def _finalize_ok(
        self,
        start: float,
        counts: _MutableCounts,
        selected: int,
    ) -> SpindumpRunSummary:
        summary = SpindumpRunSummary(
            selected=selected,
            successful=counts.successful,
            failed=counts.failed,
            cached=counts.cached,
            duration_seconds=time.monotonic() - start,
            error=None,
        )
        await self.session.emit(
            RunCompletedEvent(
                pipeline=PIPELINE_NAME,
                successful=summary.successful,
                failed=summary.failed,
                cached=summary.cached,
                duration_seconds=summary.duration_seconds,
            )
        )
        return summary

    async def _finalize_failed(
        self,
        start: float,
        counts: _MutableCounts,
        selected: int,
        error_msg: str,
    ) -> SpindumpRunSummary:
        summary = SpindumpRunSummary(
            selected=selected,
            successful=counts.successful,
            failed=counts.failed,
            cached=counts.cached,
            duration_seconds=time.monotonic() - start,
            error=error_msg,
        )
        await self.session.emit(
            RunFailedEvent(
                pipeline=PIPELINE_NAME,
                error=error_msg,
                successful=summary.successful,
                failed=summary.failed,
                cached=summary.cached,
                duration_seconds=summary.duration_seconds,
            )
        )
        return summary


__all__ = [
    "CacheCheckCallback",
    "DEFAULT_SPINDUMP_CATEGORY",
    "PublishCallback",
    "SPINDUMP_CATEGORIES",
    "SpindumpPipeline",
    "SpindumpRunSummary",
    "SpindumpWork",
    "normalize_spindump_category",
]
