"""
Phase 8: verifies Phase 7 findings with an adversarial LLM conversation, then
turns the verified findings into the issues written to `internal_flow_issues.json`.

Each finding gets its own conversation (`verification_prompts.py`) that tries
to disprove it using the same code-navigation tools the earlier phases use.
Results are cached by a hash of the finding's identity so unchanged findings
are not re-verified on the next run.
"""

import asyncio
import hashlib
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, ConfigDict, field_validator

from . import verification_prompts
from .artifacts import JsonCache
from ..knowledge_injection import prior_knowledge_block
from ..reproduction_steps import normalize_reproduction_steps
from .finding_deduper import deduplicate_findings
from ..llm_conversation import LLMRequestFn, run_tool_conversation, write_conversation_log
from ..worker_pool import run_bounded

ANSWER_KEY = "verdict"
VERDICT_CONFIRMED = "confirmed"
VERDICT_REFUTED = "refuted"
VERDICT_UNVERIFIED = "unverified"
_VALID_VERDICTS = (VERDICT_CONFIRMED, VERDICT_REFUTED)

_logger = logging.getLogger(__name__)


class _RevisedConfidence(BaseModel):
    """Validates the verifier's revised `confidence`, warning on a bad value instead of raising."""

    model_config = ConfigDict(extra="ignore")

    confidence: Optional[float] = None

    @field_validator("confidence", mode="before")
    @classmethod
    def _coerce_or_warn(cls, value: Any) -> Optional[float]:
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            _logger.warning(f"Verifier returned a non-numeric confidence {value!r}; keeping the prior confidence")
            return None

# `filter_reason` of the findings left out of the report.
FILTER_REFUTED = "refuted"
FILTER_BELOW_MIN_CONFIDENCE = "below_min_confidence"
FILTER_OUT_OF_SCOPE = "out_of_scope"

# Fields that identify a finding for caching; the function body or line a
# finding points at is covered by `summary`/`failure_scenario`, which an LLM
# rewrites whenever the underlying code or analysis changes.
_CACHE_KEY_FIELDS = ("category", "data_item", "file", "line", "summary", "failure_scenario")


def finding_cache_key(finding: Dict[str, Any]) -> str:
    """Stable hash of a finding's identity, used as its verification-cache key."""
    payload = {field: finding.get(field, "") for field in _CACHE_KEY_FIELDS}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


class LogicFindingVerifier:
    """
    Runs one adversarial verification conversation per Phase 7 finding.

    A finding whose verification fails (LLM error, empty response, or no
    parseable verdict) is not cached; it is kept with `verdict: "unverified"`
    and its key is recorded in `failed_keys`, so the next run tries it again.
    """

    def __init__(
        self,
        *,
        navigation: Any,
        llm_request_fn: LLMRequestFn,
        rate_limiter: Any,
        max_workers: int,
        max_tool_iterations: int,
        cache_path: Optional[str],
        prompts_dir: Optional[str] = None,
        logger: Optional[logging.Logger] = None,
        knowledge: Optional[Any] = None,
    ):
        self.navigation = navigation
        self.llm_request_fn = llm_request_fn
        self.rate_limiter = rate_limiter
        self.max_workers = max_workers
        self.max_tool_iterations = max_tool_iterations
        self.cache = JsonCache(cache_path)
        self.prompts_dir = prompts_dir
        self.logger = logger or logging.getLogger(__name__)
        # A `KnowledgeToolset` (or None): injects prior learnings into each finding's user prompt.
        self.knowledge = knowledge
        self.failed_keys: List[str] = []
        self._log_counter = 0
        self._log_counter_lock = asyncio.Lock()

    async def verify_all(self, findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Verify every finding; returns one verified finding per input, same order as given."""
        self.failed_keys = []
        verified: List[Optional[Dict[str, Any]]] = [None] * len(findings)
        cached = sum(1 for finding in findings if finding_cache_key(finding) in self.cache)
        self.logger.info(f"Verification: {cached} reused from cache, {len(findings) - cached} to verify")

        async def handle(item: Any) -> None:
            index, finding = item
            verified[index] = await self._verify_one(finding)

        await run_bounded(list(enumerate(findings)), handle, self.max_workers)
        return verified  # type: ignore[return-value]

    async def _verify_one(self, finding: Dict[str, Any]) -> Dict[str, Any]:
        key = finding_cache_key(finding)
        cached = self.cache.get(key)
        if cached is not None:
            return {**finding, **cached}

        system_prompt = verification_prompts.system_prompt(self.navigation.get_tool_descriptions())
        user_prompt = verification_prompts.user_prompt(finding)
        prior_knowledge = await self._prior_knowledge_for(finding)
        if prior_knowledge:
            user_prompt = f"{user_prompt}\n\n{prior_knowledge}"
        result = await run_tool_conversation(
            llm_request_fn=self.llm_request_fn,
            rate_limiter=self.rate_limiter,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            execute_tool=self.navigation.execute_tool,
            answer_key=ANSWER_KEY,
            max_iterations=self.max_tool_iterations,
            final_answer_prompt=verification_prompts.final_answer_prompt(),
        )
        await self._log(key, system_prompt, result)

        verdict = str((result.answer or {}).get("verdict", "")).lower()
        if result.answer is None or verdict not in _VALID_VERDICTS:
            self.failed_keys.append(key)
            self.logger.warning(
                f"Verification failed for finding {key[:12]}, kept unverified: {result.error or 'no usable verdict'}"
            )
            return {
                **finding,
                "verdict": VERDICT_UNVERIFIED,
                "verification_reason": result.error or "No usable verdict from the LLM",
            }

        update: Dict[str, Any] = {
            "verdict": verdict,
            "verification_reason": str(result.answer.get("reason", "")),
        }
        revised_confidence = result.answer.get("confidence")
        if revised_confidence is not None:
            parsed_confidence = _RevisedConfidence.model_validate({"confidence": revised_confidence}).confidence
            if parsed_confidence is not None:
                update["confidence"] = parsed_confidence
        corrected_steps = normalize_reproduction_steps(result.answer.get("reproduction_steps"))
        if verdict == VERDICT_CONFIRMED and corrected_steps:
            update["reproduction_steps"] = corrected_steps

        await self.cache.put(key, update)
        return {**finding, **update}

    async def _log(self, key: str, system_prompt: str, result: Any) -> None:
        if not self.prompts_dir:
            return
        async with self._log_counter_lock:
            self._log_counter += 1
            counter = self._log_counter
        await asyncio.to_thread(write_conversation_log, self.prompts_dir, counter, key[:16], system_prompt, result)

    async def _prior_knowledge_for(self, finding: Dict[str, Any]) -> Optional[str]:
        """Prior learnings for the functions named in the finding's evidence, or None."""
        if self.knowledge is None:
            return None
        evidence = finding.get("evidence")
        functions = (
            item.get("function", "") for item in evidence if isinstance(item, dict)
        ) if isinstance(evidence, list) else ()
        return await prior_knowledge_block(self.knowledge.store, self.knowledge.subject, functions)


def finalize_findings(
    verified: List[Dict[str, Any]], min_report_confidence: float, confirmed_confidence: float
) -> List[Dict[str, Any]]:
    """The issues `partition_findings` keeps."""
    return partition_findings(verified, min_report_confidence, confirmed_confidence)[0]


def partition_findings(
    verified: List[Dict[str, Any]], min_report_confidence: float, confirmed_confidence: float
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Split verified Phase 7 findings into the issues written to
    `internal_flow_issues.json` and the findings filtered out.

    Filters out refuted findings and confirmed findings below
    `min_report_confidence`; each filtered finding gets a `filter_reason`.
    Unverified findings are kept whatever their confidence, because the
    verifier never judged them. Kept findings are flagged with `needs_review`
    when their confidence is below `confirmed_confidence`, or when verification
    itself failed (`unverified`). The kept findings are de-duplicated
    (`finding_deduper.py`) and ordered by confidence (descending), then by file
    and line.
    """
    kept: List[Dict[str, Any]] = []
    filtered: List[Dict[str, Any]] = []
    for finding in verified:
        try:
            confidence = float(finding.get("confidence", 0))
        except (TypeError, ValueError):
            confidence = 0.0
        verdict = finding.get("verdict")
        if verdict == VERDICT_REFUTED:
            filtered.append({**finding, "filter_reason": FILTER_REFUTED})
            continue
        if verdict != VERDICT_UNVERIFIED and confidence < min_report_confidence:
            filtered.append({**finding, "confidence": confidence, "filter_reason": FILTER_BELOW_MIN_CONFIDENCE})
            continue
        needs_review = verdict == VERDICT_UNVERIFIED or confidence < confirmed_confidence
        kept.append({**finding, "confidence": confidence, "needs_review": needs_review})

    deduplicated = deduplicate_findings(kept)

    def sort_key(issue: Dict[str, Any]):
        try:
            line = int(issue.get("line", 0) or 0)
        except (TypeError, ValueError):
            line = 0
        return (-float(issue.get("confidence", 0)), str(issue.get("file", "")), line)

    return sorted(deduplicated, key=sort_key), filtered
