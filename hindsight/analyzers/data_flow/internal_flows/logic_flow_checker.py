"""
LogicFlowChecker — Phase 7 LLM logic checks over work units (pair, data-item, hop).

For each `WorkUnit`, the LLM can query the logic-bug catalog and the code and
contract navigation tools, then report findings where two pieces of code
disagree about the same data. Results are cached by the unit's key plus a hash
of the contracts it carries, so a unit is re-checked only when one of its
contracts changes. A unit whose check fails (LLM error, no parseable answer) is
not cached, so it is retried on the next run. A cached result with a finding
that has no `reproduction_steps` (written before findings had them) is checked
again. `max_new_units` caps how many units without a usable cached result are
sent to the LLM in one run (`--num-data-flows-to-analyze`).

Follows the shared `llm_conversation` / `worker_pool` / `artifacts` pattern used
by the other internal-flow LLM phases.
"""

import asyncio
from typing import Any, Dict, List, Optional, Set

from ....utils.log_util import get_logger
from ..knowledge_injection import prior_knowledge_block
from ..reproduction_steps import lacks_reproduction_steps, with_reproduction_steps
from . import logic_flow_prompts
from .artifacts import JsonCache
from ..llm_conversation import LLMRequestFn, run_tool_conversation, write_conversation_log
from .work_units import WorkUnit, build_work_units  # Re-exported: this is where the pipeline imports it from.
from ..worker_pool import run_bounded

logger = get_logger(__name__)

ANSWER_KEY = "findings"

__all__ = ["LogicFlowChecker", "build_work_units"]


def _cache_key(unit: WorkUnit) -> str:
    return f"{unit.key}#{unit.contract_hash}"


def _unit_key_of(cache_key: str) -> str:
    return cache_key.rsplit("#", 1)[0]


def _is_concrete_scenario(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


class LogicFlowChecker:
    """Async checker that examines work units for logic bugs, with a shared tool loop."""

    def __init__(
        self,
        *,
        navigation: Any,
        catalog: Any,
        llm_request_fn: LLMRequestFn,
        rate_limiter: Any,
        max_workers: int,
        max_tool_iterations: int,
        cache_path: Optional[str],
        prompts_dir: Optional[str] = None,
        knowledge: Optional[Any] = None,
    ):
        self.navigation = navigation
        self.catalog = catalog
        self.llm_request_fn = llm_request_fn
        self.rate_limiter = rate_limiter
        self.max_workers = max_workers
        self.max_tool_iterations = max_tool_iterations
        self.prompts_dir = prompts_dir
        # A `KnowledgeToolset` (or None): injects prior learnings into each unit's user prompt.
        self.knowledge = knowledge
        self._cache = JsonCache(cache_path)
        # Keys of units whose check failed in the last check_all() call (not cached).
        self.failed_unit_keys: List[str] = []
        # Keys of units left unchecked by `max_new_units` in the last check_all() call.
        self.skipped_unit_keys: List[str] = []
        # Keys of units sent to the LLM (no usable cached result) in the last check_all() call.
        self.checked_unit_keys: List[str] = []
        self._counter = 0
        self._counter_lock = asyncio.Lock()

    def _execute_tool(self, tool_name: str, params: Dict[str, Any]) -> str:
        """Route a tool call to the logic-bug catalog or the code navigation server."""
        if tool_name in getattr(self.catalog, "TOOL_NAMES", ()):
            return self.catalog.execute_tool(tool_name, params)
        return self.navigation.execute_tool(tool_name, params)

    def _system_prompt(self) -> str:
        return logic_flow_prompts.system_prompt(
            code_tools=self.navigation.get_tool_descriptions(),
            catalog_tools=self.catalog.get_tool_descriptions(),
            category_ids=list(getattr(self.catalog, "category_ids", [])),
        )

    def _has_usable_result(self, cache_key: str) -> bool:
        return cache_key in self._cache and not lacks_reproduction_steps(self._cache.get(cache_key))

    async def _prior_knowledge_for(self, unit: WorkUnit) -> Optional[str]:
        """Prior learnings for the functions in `unit`, or None."""
        if self.knowledge is None:
            return None
        return await prior_knowledge_block(self.knowledge.store, self.knowledge.subject, unit.functions)

    def analyzed_unit_keys(self) -> Set[str]:
        """Unit keys with a usable cached result for any contract hash (checked in an earlier run)."""
        return {_unit_key_of(key) for key in self._cache.keys() if self._has_usable_result(key)}

    async def _next_counter(self) -> int:
        async with self._counter_lock:
            self._counter += 1
            return self._counter

    def _finalize_findings(self, unit: WorkUnit, raw: List[Any]) -> List[Dict[str, Any]]:
        """
        Drop findings with no concrete, non-empty `failure_scenario` or an unknown
        `category`, and annotate the rest with the unit that produced them.
        """
        category_ids = set(getattr(self.catalog, "category_ids", []))
        findings = []
        for item in raw:
            if not isinstance(item, dict):
                logger.warning(f"Unit {unit.key}: dropping a finding that is not a JSON object: {item!r}")
                continue
            if not _is_concrete_scenario(item.get("failure_scenario")):
                logger.warning(
                    f"Unit {unit.key}: dropping finding with no concrete failure_scenario: {item!r}"
                )
                continue
            if item.get("category") not in category_ids:
                logger.warning(
                    f"Unit {unit.key}: dropping finding with unknown category {item.get('category')!r}"
                )
                continue
            findings.append({
                **with_reproduction_steps(item),
                "unit_key": unit.key,
                "unit_type": unit.unit_type,
            })
        return findings

    async def _check_unit(self, unit: WorkUnit) -> Optional[List[Dict[str, Any]]]:
        """Run one conversation for `unit`. Returns None (not []) when the check failed."""
        system_prompt = self._system_prompt()
        user_prompt = logic_flow_prompts.user_prompt(unit)
        prior_knowledge = await self._prior_knowledge_for(unit)
        if prior_knowledge:
            user_prompt = f"{user_prompt}\n\n{prior_knowledge}"

        result = await run_tool_conversation(
            llm_request_fn=self.llm_request_fn,
            rate_limiter=self.rate_limiter,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            execute_tool=self._execute_tool,
            answer_key=ANSWER_KEY,
            max_iterations=self.max_tool_iterations,
            final_answer_prompt=logic_flow_prompts.final_answer_prompt(),
        )

        counter = await self._next_counter()
        await asyncio.to_thread(
            write_conversation_log, self.prompts_dir, counter, unit.key, system_prompt, result
        )

        if result.answer is None:
            logger.warning(f"Unit {unit.key}: logic check failed ({result.error}); will be retried")
            return None

        raw = result.answer.get(ANSWER_KEY, [])
        if not isinstance(raw, list):
            raw = []
        return self._finalize_findings(unit, raw)

    async def check_all(self, units: List[WorkUnit], max_new_units: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Check every unit without a usable cached result, at most `max_new_units`
        of them (in the order given; None means no limit). Return the findings of
        all given units (cached or freshly checked), in the order `units` was given.
        A unit left out by the limit contributes only the findings it has in the cache.
        """
        self.failed_unit_keys = []
        uncached = [unit for unit in units if not self._has_usable_result(_cache_key(unit))]
        if len(uncached) != len(units):
            logger.info(
                f"Skipping {len(units) - len(uncached)} already-cached units, "
                f"checking {len(uncached)} remaining"
            )
        self.skipped_unit_keys = []
        if max_new_units is not None and len(uncached) > max_new_units:
            self.skipped_unit_keys = [unit.key for unit in uncached[max_new_units:]]
            uncached = uncached[:max_new_units]
            logger.info(
                f"--num-data-flows-to-analyze {max_new_units}: checking {len(uncached)} new units, "
                f"leaving {len(self.skipped_unit_keys)} for a later run"
            )
        self.checked_unit_keys = [unit.key for unit in uncached]

        results: Dict[str, List[Dict[str, Any]]] = {}

        async def _handle(unit: WorkUnit) -> None:
            key = _cache_key(unit)
            try:
                findings = await self._check_unit(unit)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"Error checking unit {unit.key}: {e}")
                findings = None

            if findings is None:
                self.failed_unit_keys.append(unit.key)
                results[key] = []
                return

            results[key] = findings
            await self._cache.put(key, findings)

        if uncached:
            await run_bounded(uncached, _handle, self.max_workers)
        elif units and not self.skipped_unit_keys:
            logger.info("All units already cached — skipping LLM analysis")

        all_findings: List[Dict[str, Any]] = []
        for unit in units:
            key = _cache_key(unit)
            all_findings.extend(results.get(key, self._cache.get(key, [])))
        return all_findings
