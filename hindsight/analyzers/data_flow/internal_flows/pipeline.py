"""
Internal Flow Pipeline - runs the `--check-data-flows` phases in order.

    Phase 2  state accesses          state_accesses.json
    Phase 3  data-flow graph         data_flow_graph.json, data_items.json
    Phase 5  prioritize data items   prioritized_data_items.json
             plan the units of work  logic_check_skipped_units.json
    For each batch of units:
      Phase 4  function contracts      function_contracts.json, contract_cache.json   (LLM)
      Phase 6  deterministic checks    logic_precheck_candidates.json
      Phase 7  LLM logic checks        logic_check_cache.json,
                                       prompts_sent/internal_flows/                   (LLM)
      Phase 8  verify and de-duplicate internal_flow_issues.json,
                                       internal_flow_filtered_findings.json           (LLM)
    Phase 9  HTML report             reports directory

Phase 5 runs before Phase 4 because contracts are only written for functions
that touch prioritized data items (plan decision D3).

The units of work are planned once (their order and keys do not depend on
contracts), then checked in batches of `batch_size`. A batch writes contracts
only for the functions of its units, and after each batch every artifact holds
the results so far: `internal_flow_issues.json` has all issues found so far,
and `logic_check_skipped_units.json` lists the units over the budget plus the
units not reached yet. A run stopped early (Ctrl-C) therefore leaves issues
that `--generate-report-from-existing-issues` can report.

Every phase uses the directory/file filters (`include_function`): Phase 2 only
reads included functions, Phase 4 only writes contracts for included
functions, and issues located in an excluded file are not reported.

`max_new_flows` (`--num-data-flows-to-analyze`) caps the Phase 7 units of work
that have no usable cached result, across all batches. A batch checks its units
checked in an earlier run plus new ones while the cap allows, and writes
contracts only for those, so the cap also bounds the contract work. When it is
set, it is the only limit on new work: the work-unit and contract-function caps
are lifted, and the data-item cap is widened until the plan holds
`max_new_flows` units not checked in an earlier run (or every data item is in).

With a knowledge toolset, every LLM phase can call `lookup_knowledge` and
`store_knowledge` (see `data_flow/knowledge_toolset.py`).

The pipeline takes typed inputs and writes artifacts under `data_flow_dir`. It
never prints or exits; the data flow analyzer CLI owns that. All artifacts are
written atomically, and every LLM phase keeps a cache, so a canceled run
resumes where it stopped.

The run also records what it did not check or report: units of work left out
by the work-unit budget or not reached yet (`logic_check_skipped_units.json`) and findings
filtered out of the issues (`internal_flow_filtered_findings.json`, each with a
`filter_reason`). The HTML report shows both counts, so a reviewer can tell an
area without findings from one that was skipped or filtered. The LLM client is opened on the first uncached
request, so a fully cached rerun makes no LLM connection.
"""

import asyncio
import logging
import os
from dataclasses import dataclass, field
from typing import Any, AsyncContextManager, Callable, Dict, List, Optional, Set, Tuple

from ....core.constants import (
    INTERNAL_FLOW_BATCH_SIZE,
    INTERNAL_FLOW_CONFIRMED_CONFIDENCE,
    INTERNAL_FLOW_MAX_DATA_ITEMS,
    INTERNAL_FLOW_MAX_FUNCTIONS,
    INTERNAL_FLOW_MAX_TOOL_ITERATIONS,
    INTERNAL_FLOW_MAX_WORK_UNITS,
    INTERNAL_FLOW_MIN_REPORT_CONFIDENCE,
    INTERNAL_FLOW_RATE_LIMIT,
    INTERNAL_FLOW_RETRY_BACKOFF_SECONDS,
    LLM_PROVIDER_RATE_WINDOW_SECONDS,
    PROTOCOL_EDGES_MAX_FAN_OUT,
)
from ....core.lang_util.call_graph_util import CallGraph, load_call_graph_from_json
from ....llm.rate_limit import AsyncRateLimiter
from ..protocol_edges import add_protocol_edges
from ..selector_edges import add_selector_edges
from . import artifacts
from .data_flow_graph import DataFlowGraph
from .lazy_llm import LazyLLM
from ..llm_conversation import LLMRequestFn
from .models import StateAccessIndex
from .work_units import WorkUnit, WorkUnitPlan

# `(function_name, file_path) -> bool`: True if the function passes the directory/file filters.
FunctionFilter = Callable[[str, str], bool]
# Opens the LLM client for the run and yields the `(system_prompt, messages) -> str` callable.
LLMOpener = Callable[[], AsyncContextManager[LLMRequestFn]]


@dataclass
class InternalFlowSettings:
    """Tunable limits, from the config file with constants as defaults."""

    max_workers: int
    max_data_items: int = INTERNAL_FLOW_MAX_DATA_ITEMS
    max_functions: int = INTERNAL_FLOW_MAX_FUNCTIONS
    max_work_units: int = INTERNAL_FLOW_MAX_WORK_UNITS
    batch_size: int = INTERNAL_FLOW_BATCH_SIZE
    include_items: List[str] = field(default_factory=list)
    max_tool_iterations: int = INTERNAL_FLOW_MAX_TOOL_ITERATIONS
    rate_limit: int = INTERNAL_FLOW_RATE_LIMIT
    retry_backoff_seconds: float = INTERNAL_FLOW_RETRY_BACKOFF_SECONDS
    min_report_confidence: float = INTERNAL_FLOW_MIN_REPORT_CONFIDENCE
    confirmed_confidence: float = INTERNAL_FLOW_CONFIRMED_CONFIDENCE
    # Same key as Step 6, so both analyses build the same call graph
    protocol_edges_max_fan_out: int = PROTOCOL_EDGES_MAX_FAN_OUT
    # Most units of work without a cached result to check in one run; None means no limit.
    # When set, max_work_units and max_functions do not apply and max_data_items is only a starting point.
    max_new_flows: Optional[int] = None

    @classmethod
    def from_config(cls, config: Dict[str, Any], max_workers: int) -> "InternalFlowSettings":
        max_new_flows = config.get("num_data_flows_to_analyze")
        return cls(
            max_new_flows=None if max_new_flows is None else int(max_new_flows),
            max_workers=max_workers,
            max_data_items=int(config.get("internal_flow_max_data_items", INTERNAL_FLOW_MAX_DATA_ITEMS)),
            max_functions=int(config.get("internal_flow_max_functions", INTERNAL_FLOW_MAX_FUNCTIONS)),
            max_work_units=int(config.get("internal_flow_max_work_units", INTERNAL_FLOW_MAX_WORK_UNITS)),
            batch_size=int(config.get("internal_flow_batch_size", INTERNAL_FLOW_BATCH_SIZE)),
            include_items=list(config.get("internal_flow_include_items", []) or []),
            protocol_edges_max_fan_out=int(config.get("protocol_edges_max_fan_out", PROTOCOL_EDGES_MAX_FAN_OUT)),
        )


@dataclass
class InternalFlowResult:
    """What the run produced, for the caller to log."""

    issues: List[Dict[str, Any]]
    report_path: Optional[str]
    failed_work_count: int
    skipped_work_count: int = 0


@dataclass
class _BatchRun:
    """The LLM phase workers of a run and what its batches have produced so far."""

    contract_analyzer: Any
    checker: Any
    verifier: Any
    # Shared with the navigation server, so the LLM can read every contract written so far.
    contracts: Dict[str, Dict[str, Any]]
    verified: List[Dict[str, Any]] = field(default_factory=list)
    issues: List[Dict[str, Any]] = field(default_factory=list)
    filtered_by_reason: Dict[str, int] = field(default_factory=dict)
    failed_unit_keys: List[str] = field(default_factory=list)
    # Units left unchecked by `max_new_flows`, for a later run.
    left_for_later_keys: List[str] = field(default_factory=list)
    batches_checked: int = 0


class InternalFlowPipeline:
    """Runs Phases 2-9 for one repository."""

    def __init__(
        self,
        *,
        repo_path: str,
        project_name: str,
        call_graph_data: List[Dict[str, Any]],
        data_flow_dir: str,
        reports_dir: str,
        settings: InternalFlowSettings,
        include_function: FunctionFilter,
        open_llm: LLMOpener,
        logger: Optional[logging.Logger] = None,
        knowledge: Optional[Any] = None,
    ):
        self.repo_path = repo_path
        self.project_name = project_name
        self.call_graph_data = call_graph_data
        self.data_flow_dir = data_flow_dir
        self.reports_dir = reports_dir
        self.settings = settings
        self.include_function = include_function
        self.open_llm = open_llm
        self.logger = logger or logging.getLogger(__name__)
        # A `KnowledgeToolset` (or None) offered to every LLM phase.
        self.knowledge = knowledge
        self.prompts_dir = os.path.join(data_flow_dir, artifacts.PROMPTS_SUBDIR)

    def _path(self, file_name: str) -> str:
        return os.path.join(self.data_flow_dir, file_name)

    async def _write(self, file_name: str, data: Any) -> str:
        path = self._path(file_name)
        await asyncio.to_thread(artifacts.write_json_atomic, path, data)
        return path

    async def run(self) -> InternalFlowResult:
        index = await self._extract_state_accesses()
        call_graph = await self._build_call_graph()
        graph = await self._build_data_flow_graph(call_graph, index)

        rate_limiter = AsyncRateLimiter(
            max_requests=self.settings.rate_limit, window_seconds=LLM_PROVIDER_RATE_WINDOW_SECONDS
        )
        async with LazyLLM(self.open_llm) as llm:
            llm_request_fn = llm.request
            contracts: Dict[str, Dict[str, Any]] = {}
            navigation = self._navigation_server(call_graph, graph, contracts)
            batch_run = _BatchRun(
                contract_analyzer=self._contract_analyzer(graph, navigation, llm_request_fn, rate_limiter),
                checker=self._logic_checker(navigation, llm_request_fn, rate_limiter),
                verifier=self._verifier(navigation, llm_request_fn, rate_limiter),
                contracts=contracts,
            )
            # Planned after the checker exists so the plan can count the units checked in earlier runs.
            prioritized, plan = await self._prioritize_and_plan(graph, batch_run.checker.analyzed_unit_keys())
            await self._run_batches(graph, prioritized, plan, batch_run)
            if not llm.opened:
                self.logger.info("All LLM results were reused from earlier runs; no LLM request was made")

        failed_units = len(batch_run.failed_unit_keys)
        report_path = await self._write_report(
            batch_run.issues, failed_units, plan.skipped_by_type(), batch_run.filtered_by_reason
        )
        return InternalFlowResult(
            issues=batch_run.issues,
            report_path=report_path,
            failed_work_count=failed_units,
            skipped_work_count=len(batch_run.left_for_later_keys),
        )

    # ------------------------------------------------------------------
    # Phase 2-3: deterministic facts
    # ------------------------------------------------------------------

    async def _extract_state_accesses(self) -> StateAccessIndex:
        from .state_access import extract_state_accesses, summarize_accesses

        self.logger.info("\n\n=== INTERNAL FLOWS: STATE ACCESS EXTRACTION ===")
        index = await asyncio.to_thread(
            extract_state_accesses, self.call_graph_data, self.repo_path, self.include_function
        )
        path = await self._write(artifacts.STATE_ACCESSES_FILE, index.to_dict())
        summary = summarize_accesses(index)
        self.logger.info(f"State accesses: {len(index.accesses)} in {len(index.functions)} functions")
        self.logger.info(f"  By kind: {summary['by_kind']}")
        self.logger.info(f"  By item type: {summary['by_item_type']}")
        self.logger.info(f"  Output: {path}")
        return index

    async def _build_call_graph(self) -> CallGraph:
        def _build() -> CallGraph:
            call_graph = load_call_graph_from_json(self.call_graph_data)
            add_selector_edges(call_graph, self.call_graph_data, self.repo_path)
            add_protocol_edges(
                call_graph, self.call_graph_data, self.repo_path,
                fan_out_cap=self.settings.protocol_edges_max_fan_out,
            )
            return call_graph

        return await asyncio.to_thread(_build)

    async def _build_data_flow_graph(self, call_graph: CallGraph, index: StateAccessIndex) -> DataFlowGraph:
        self.logger.info("\n\n=== INTERNAL FLOWS: DATA-FLOW GRAPH ===")
        graph = await asyncio.to_thread(DataFlowGraph, call_graph, index)
        await self._write(artifacts.DATA_FLOW_GRAPH_FILE, graph.graph_to_dict())
        path = await self._write(artifacts.DATA_ITEMS_FILE, graph.items_to_dict())
        self.logger.info(f"Data items: {len(graph.items)}, paired operations: {len(graph.pairs)}")
        self.logger.info(f"  Output: {path}")
        return graph

    async def _prioritize_and_plan(
        self, graph: DataFlowGraph, analyzed_keys: Set[str]
    ) -> Tuple[List[Dict[str, Any]], WorkUnitPlan]:
        """
        Prioritize the data items and plan the units of work.

        Without `max_new_flows`, the data-item and work-unit caps of the settings
        apply. With it, `max_new_flows` is the only limit: the plan has no work-unit
        cap, and the data-item cap doubles until the plan holds `max_new_flows`
        units not in `analyzed_keys` (or every data item is in). Items are taken
        in score order, so the units of a smaller set stay in a larger one and
        units checked in earlier runs keep being reused.
        """
        max_items = self.settings.max_data_items
        while True:
            prioritized = await self._prioritize_data_items(graph, max_items)
            plan = await self._plan_work_units(graph, prioritized)
            if self.settings.max_new_flows is None or len(prioritized) >= len(graph.items):
                return prioritized, plan
            new_units = sum(1 for unit in plan.units if unit.key not in analyzed_keys)
            if new_units >= self.settings.max_new_flows:
                return prioritized, plan
            max_items = max(1, max_items) * 2
            self.logger.info(
                f"Plan has {new_units} units of work not checked before, fewer than "
                f"--num-data-flows-to-analyze {self.settings.max_new_flows}; widening to {max_items} data items"
            )

    async def _prioritize_data_items(self, graph: DataFlowGraph, max_items: int) -> List[Dict[str, Any]]:
        from .data_item_prioritizer import prioritize_data_items

        self.logger.info("\n\n=== INTERNAL FLOWS: DATA ITEM PRIORITIZATION ===")
        selected, skipped = prioritize_data_items(graph, max_items, self.settings.include_items)
        path = await self._write(
            artifacts.PRIORITIZED_DATA_ITEMS_FILE, {"selected": selected, "skipped_by_type": skipped}
        )
        self.logger.info(f"Prioritized {len(selected)} of {len(graph.items)} data items")
        if skipped:
            self.logger.info(f"  Skipped data items by type: {skipped}")
        self.logger.info(f"  Output: {path}")
        return selected

    async def _plan_work_units(self, graph: DataFlowGraph, prioritized: List[Dict[str, Any]]) -> WorkUnitPlan:
        from .work_units import plan_work_units

        self.logger.info("\n\n=== INTERNAL FLOWS: WORK UNIT PLAN ===")
        # The order and keys of the units do not depend on contracts or hints, so the
        # units are planned once, before any contract exists; each batch attaches its own.
        max_units = self._work_unit_cap()
        plan = await asyncio.to_thread(plan_work_units, graph, prioritized, {}, [], max_units)
        self.logger.info(
            f"Planned {len(plan.units)} units of work (cap {'none' if max_units is None else max_units}), "
            f"in batches of {max(1, self.settings.batch_size)}"
        )
        if plan.skipped:
            self.logger.warning(
                f"  Units of work over the budget, not checked: {len(plan.skipped)} {plan.skipped_by_type()}"
            )
        return plan

    def _work_unit_cap(self) -> Optional[int]:
        """`max_work_units`, or None (no cap) when `max_new_flows` limits the new work instead."""
        return None if self.settings.max_new_flows is not None else self.settings.max_work_units

    def _contract_function_cap(self) -> Optional[int]:
        """`max_functions`, or None (no cap) when `max_new_flows` limits the new work instead."""
        return None if self.settings.max_new_flows is not None else self.settings.max_functions

    # ------------------------------------------------------------------
    # Batches of Phases 4, 6, 7 and 8
    # ------------------------------------------------------------------

    async def _run_batches(
        self, graph: DataFlowGraph, prioritized: List[Dict[str, Any]], plan: WorkUnitPlan, batch_run: _BatchRun
    ) -> None:
        """
        Check the planned units one batch at a time. After each batch the issues
        found so far are in `internal_flow_issues.json`, so a run stopped early
        still leaves issues to report.
        """
        from .work_batches import select_units_to_check, split_into_batches

        batches = split_into_batches(plan.units, self.settings.batch_size)
        allowed_functions = self._contract_functions(graph, prioritized)
        analyzed_keys = batch_run.checker.analyzed_unit_keys()
        remaining_new_units = self.settings.max_new_flows
        await self._write_skipped_units(plan, plan.units)

        for number, batch in enumerate(batches, start=1):
            to_check, left_for_later = select_units_to_check(batch, analyzed_keys, remaining_new_units)
            batch_run.left_for_later_keys += [unit.key for unit in left_for_later]
            if to_check:
                self.logger.info(
                    f"\n\n=== INTERNAL FLOWS: BATCH {number}/{len(batches)} ({len(to_check)} units of work) ==="
                )
                await self._run_batch(graph, prioritized, to_check, allowed_functions, remaining_new_units, batch_run)
                if remaining_new_units is not None:
                    remaining_new_units = max(0, remaining_new_units - len(batch_run.checker.checked_unit_keys))
            await self._write_skipped_units(plan, [unit for later in batches[number:] for unit in later])

        if batch_run.left_for_later_keys:
            self.logger.info(
                f"--num-data-flows-to-analyze {self.settings.max_new_flows}: "
                f"{len(batch_run.left_for_later_keys)} units left for a later run"
            )
        if batch_run.batches_checked == 0:
            # No batch wrote the issues; write the (empty) issues and filtered findings anyway.
            await self._publish_issues(batch_run)

    async def _run_batch(
        self,
        graph: DataFlowGraph,
        prioritized: List[Dict[str, Any]],
        units: List[WorkUnit],
        allowed_functions: List[str],
        max_new_units: Optional[int],
        batch_run: _BatchRun,
    ) -> None:
        from .work_batches import contract_functions_for
        from .work_units import with_context

        functions = [f for f in contract_functions_for(units, allowed_functions) if f not in batch_run.contracts]
        await self._summarize_contracts(functions, batch_run)
        candidates = await self._run_prechecks(graph, prioritized, batch_run.contracts)
        units = [with_context(unit, batch_run.contracts, candidates) for unit in units]
        findings = await self._run_logic_checks(units, max_new_units, batch_run)
        await self._verify_findings(findings, batch_run)
        batch_run.batches_checked += 1

    async def _write_skipped_units(self, plan: WorkUnitPlan, not_reached: List[WorkUnit]) -> str:
        """
        Write the units over the budget plus the units no batch has reached yet.
        Written every run and after every batch, so a report regenerated after a
        stopped run counts the units it did not check.
        """
        from .work_units import units_to_dicts

        return await self._write(
            artifacts.LOGIC_CHECK_SKIPPED_UNITS_FILE, plan.skipped_to_dicts() + units_to_dicts(not_reached)
        )

    # ------------------------------------------------------------------
    # Phase 4: contracts (LLM)
    # ------------------------------------------------------------------

    def _navigation_server(self, call_graph: CallGraph, graph: DataFlowGraph, contracts: Dict[str, Any]):
        from .internal_flow_navigation import InternalFlowNavigationServer

        return InternalFlowNavigationServer(
            repo_path=self.repo_path,
            call_graph_data=self.call_graph_data,
            call_graph=call_graph,
            data_flow_graph=graph,
            contracts=contracts,
            knowledge=self.knowledge,
        )

    def _contract_functions(self, graph: DataFlowGraph, prioritized: List[Dict[str, Any]]) -> List[str]:
        """
        Functions that may get a contract: those of the prioritized data items
        that pass the directory/file filters. Each batch summarizes the ones its
        units need (`work_batches.contract_functions_for`).
        """
        from .function_contract_analyzer import select_contract_functions

        functions = select_contract_functions(
            graph, [item["item_id"] for item in prioritized], self._contract_function_cap()
        )
        function_files = self._function_files()
        included = [
            f for f in functions
            if not function_files.get(f) or any(self.include_function(f, path) for path in function_files[f])
        ]
        if len(included) != len(functions):
            self.logger.info(f"Directory/file filters removed {len(functions) - len(included)} contract functions")
        return included

    def _function_files(self) -> Dict[str, List[str]]:
        """Function name -> the files that define it, from the merged call graph."""
        files: Dict[str, List[str]] = {}
        for file_entry in self.call_graph_data if isinstance(self.call_graph_data, list) else []:
            path = file_entry.get("file", "")
            for function in file_entry.get("functions", []) or []:
                name = function.get("function", "") if isinstance(function, dict) else ""
                if name and path:
                    files.setdefault(name, []).append(path)
        return files

    def _contract_analyzer(
        self, graph: DataFlowGraph, navigation: Any, llm_request_fn: LLMRequestFn, rate_limiter: AsyncRateLimiter
    ):
        from .function_contract_analyzer import FunctionContractAnalyzer

        return FunctionContractAnalyzer(
            navigation=navigation,
            data_flow_graph=graph,
            llm_request_fn=llm_request_fn,
            rate_limiter=rate_limiter,
            max_workers=self.settings.max_workers,
            max_tool_iterations=self.settings.max_tool_iterations,
            cache_path=self._path(artifacts.CONTRACT_CACHE_FILE),
            prompts_dir=os.path.join(self.prompts_dir, "contracts"),
            retry_backoff_seconds=self.settings.retry_backoff_seconds,
        )

    async def _summarize_contracts(self, functions: List[str], batch_run: _BatchRun) -> None:
        """Add the contracts of `functions` to the run's contracts and write all contracts so far."""
        self.logger.info("\n\n=== INTERNAL FLOWS: FUNCTION CONTRACTS ===")
        cap = self._contract_function_cap()
        self.logger.info(f"Summarizing {len(functions)} functions (cap {'none' if cap is None else cap})")
        failed = 0
        if functions:
            batch_run.contracts.update(await batch_run.contract_analyzer.analyze_all(functions))
            failed = len(batch_run.contract_analyzer.failed_functions)
        path = await self._write(artifacts.FUNCTION_CONTRACTS_FILE, batch_run.contracts)
        self.logger.info(f"Contracts: {len(batch_run.contracts)} written, {failed} failed")
        self.logger.info(f"  Output: {path}")

    # ------------------------------------------------------------------
    # Phase 6-7: checks
    # ------------------------------------------------------------------

    async def _run_prechecks(
        self, graph: DataFlowGraph, prioritized: List[Dict[str, Any]], contracts: Dict[str, Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        from .logic_prechecks import run_prechecks

        self.logger.info("\n\n=== INTERNAL FLOWS: DETERMINISTIC PRE-CHECKS ===")
        item_ids = {item["item_id"] for item in prioritized}
        candidates = await asyncio.to_thread(run_prechecks, graph, contracts, item_ids)
        path = await self._write(artifacts.LOGIC_PRECHECK_CANDIDATES_FILE, candidates)
        by_check: Dict[str, int] = {}
        for candidate in candidates:
            by_check[candidate["check"]] = by_check.get(candidate["check"], 0) + 1
        self.logger.info(f"Pre-check candidates: {len(candidates)} {by_check}")
        self.logger.info(f"  Output: {path}")
        return candidates

    async def _run_logic_checks(
        self, units: List[WorkUnit], max_new_units: Optional[int], batch_run: _BatchRun
    ) -> List[Dict[str, Any]]:
        self.logger.info("\n\n=== INTERNAL FLOWS: LLM LOGIC CHECKS ===")
        self.logger.info(f"Checking {len(units)} units of work")
        checker = batch_run.checker
        findings = await checker.check_all(units, max_new_units)
        batch_run.failed_unit_keys += checker.failed_unit_keys
        batch_run.left_for_later_keys += checker.skipped_unit_keys
        failed = len(checker.failed_unit_keys)
        self.logger.info(f"Logic checks: {len(findings)} raw findings, {failed} units failed")
        if failed:
            self.logger.warning(f"  Units whose check failed (not cached, checked again on the next run): {failed}")
        return findings

    def _logic_checker(self, navigation: Any, llm_request_fn: LLMRequestFn, rate_limiter: AsyncRateLimiter):
        from ....core.knowledge.logic_bug_catalog import LogicBugCatalog
        from .logic_flow_checker import LogicFlowChecker

        return LogicFlowChecker(
            navigation=navigation,
            catalog=LogicBugCatalog(),
            llm_request_fn=llm_request_fn,
            rate_limiter=rate_limiter,
            max_workers=self.settings.max_workers,
            max_tool_iterations=self.settings.max_tool_iterations,
            cache_path=self._path(artifacts.LOGIC_CHECK_CACHE_FILE),
            prompts_dir=os.path.join(self.prompts_dir, "checks"),
            knowledge=self.knowledge,
        )

    # ------------------------------------------------------------------
    # Phase 8-9: verification and report
    # ------------------------------------------------------------------

    def _verifier(self, navigation: Any, llm_request_fn: LLMRequestFn, rate_limiter: AsyncRateLimiter):
        from .logic_finding_verifier import LogicFindingVerifier

        return LogicFindingVerifier(
            navigation=navigation,
            llm_request_fn=llm_request_fn,
            rate_limiter=rate_limiter,
            max_workers=self.settings.max_workers,
            max_tool_iterations=self.settings.max_tool_iterations,
            cache_path=self._path(artifacts.VERIFICATION_CACHE_FILE),
            prompts_dir=os.path.join(self.prompts_dir, "verification"),
            knowledge=self.knowledge,
        )

    async def _verify_findings(self, findings: List[Dict[str, Any]], batch_run: _BatchRun) -> None:
        self.logger.info("\n\n=== INTERNAL FLOWS: VERIFICATION AND DE-DUPLICATION ===")
        batch_run.verified += await batch_run.verifier.verify_all(findings)
        await self._publish_issues(batch_run)

    async def _publish_issues(self, batch_run: _BatchRun) -> None:
        """
        Turn all findings verified so far into issues and write them. Runs after
        every batch: verification results are cached, so this needs no LLM, and
        de-duplication sees the findings of every batch.
        """
        from .internal_flow_report_writer import count_by
        from .logic_finding_verifier import FILTER_OUT_OF_SCOPE, partition_findings

        issues, filtered = partition_findings(
            batch_run.verified, self.settings.min_report_confidence, self.settings.confirmed_confidence
        )
        # The LLM can report an issue in a file it only read for context.
        in_scope = [issue for issue in issues if self._issue_in_scope(issue)]
        if len(in_scope) != len(issues):
            self.logger.info(f"Directory/file filters removed {len(issues) - len(in_scope)} issues in excluded files")
        filtered += [
            {**issue, "filter_reason": FILTER_OUT_OF_SCOPE} for issue in issues if not self._issue_in_scope(issue)
        ]
        issues = in_scope
        path = await self._write(artifacts.INTERNAL_FLOW_ISSUES_FILE, issues)
        filtered_path = await self._write(artifacts.FILTERED_FINDINGS_FILE, filtered)
        filtered_by_reason = count_by(filtered, "filter_reason")
        batch_run.issues = issues
        batch_run.filtered_by_reason = filtered_by_reason

        by_category: Dict[str, int] = {}
        for issue in issues:
            by_category[issue.get("category", "unknown")] = by_category.get(issue.get("category", "unknown"), 0) + 1
        needs_review = sum(1 for issue in issues if issue.get("needs_review"))
        self.logger.info(f"Internal flow issues so far: {len(issues)} ({needs_review} need review)")
        self.logger.info(f"  By category: {by_category}")
        self.logger.info(f"  Output: {path}")
        if filtered:
            self.logger.info(f"Findings not reported: {len(filtered)} {filtered_by_reason}")
            self.logger.info(f"  Output: {filtered_path}")

    def _issue_in_scope(self, issue: Dict[str, Any]) -> bool:
        file_path = str(issue.get("file", "") or "")
        return not file_path or self.include_function("", file_path)

    async def _write_report(
        self,
        issues: List[Dict[str, Any]],
        failed_units: int,
        skipped_by_type: Dict[str, int],
        filtered_by_reason: Dict[str, int],
    ) -> str:
        from .internal_flow_report_writer import write_internal_flow_report

        self.logger.info("\n\n=== INTERNAL FLOWS: REPORT ===")
        report_path = await asyncio.to_thread(
            write_internal_flow_report,
            issues,
            self.reports_dir,
            self.project_name,
            failed_units,
            skipped_by_type,
            filtered_by_reason,
        )
        self.logger.info(f"  HTML report: {report_path}")
        return report_path
