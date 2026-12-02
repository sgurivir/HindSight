"""
Function Contract Analyzer (Phase 4 of `--check-data-flows`).

Summarizes what each selected function promises and assumes (its contract;
see `contract_schema.py`) by giving the LLM the function's Phase 2/3 facts
(state accesses, callers, callees) and letting it read the function body
through `InternalFlowNavigationServer`. Modeled on `ExternalInputAnalyzer` /
`FlowVulnerabilityAnalyzer`: a bounded async worker pool, a shared rate
limiter, one `run_tool_conversation` per function, an incremental on-disk
cache, and one retry round for functions whose analysis failed.
"""

import asyncio
import hashlib
import json
import logging
from typing import Any, Dict, List, Optional

from .artifacts import JsonCache
from .contract_schema import validate_contract
from .function_contract_prompts import final_answer_prompt, system_prompt, user_prompt
from ..llm_conversation import LLMRequestFn, run_tool_conversation, write_conversation_log
from ..worker_pool import run_bounded

logger = logging.getLogger(__name__)


def select_contract_functions(graph: Any, item_ids: List[str], max_functions: Optional[int]) -> List[str]:
    """
    Functions to summarize: those that write, read or mutate `item_ids`
    (primary), then their direct callers and callees (secondary), capped at
    `max_functions` (None means no limit). Order is deterministic (alphabetical within each group,
    primary before secondary) regardless of `item_ids` order, so the same
    inputs always select the same functions.
    """
    primary = set()
    for item_id in item_ids:
        primary.update(graph.writers_of(item_id))
        primary.update(graph.readers_of(item_id))
        primary.update(graph.mutators_of(item_id))
    primary_sorted = sorted(primary)

    secondary = set()
    for function in primary_sorted:
        secondary.update(graph.callers_of(function))
        secondary.update(graph.callees_of(function))
    secondary_sorted = sorted(secondary - primary)

    selected = primary_sorted + secondary_sorted
    return selected if max_functions is None else selected[:max_functions]


class FunctionContractAnalyzer:
    """
    Async analyzer that produces one contract per requested function.

    Cache key: `"<function>#<body_hash>"`. For a function with Phase 2 facts
    (`data_flow_graph.functions[function]`), `body_hash` is the sha256 the
    state-access extractor already computed from the function body, so an
    edited function gets a new key and is re-summarized. For a function
    without Phase 2 facts (languages Phase 2 does not cover; see plan D2),
    the analyzer reads the body itself through the navigation server and
    hashes it; if the body cannot be read at all, the key falls back to the
    bare function name.
    """

    def __init__(
        self,
        *,
        navigation: Any,
        data_flow_graph: Any,
        llm_request_fn: LLMRequestFn,
        rate_limiter: Any,
        max_workers: int,
        max_tool_iterations: int,
        cache_path: Optional[str],
        prompts_dir: Optional[str],
        retry_backoff_seconds: float,
    ):
        self.navigation = navigation
        self.data_flow_graph = data_flow_graph
        self.llm_request_fn = llm_request_fn
        self.rate_limiter = rate_limiter
        self.max_workers = max_workers
        self.max_tool_iterations = max_tool_iterations
        self.prompts_dir = prompts_dir
        self.retry_backoff_seconds = retry_backoff_seconds
        self._cache = JsonCache(cache_path)
        self.failed_functions: List[str] = []
        self._counter = 0

    def _cache_key(self, function: str) -> str:
        facts = self.data_flow_graph.functions.get(function)
        if facts is not None:
            return f"{function}#{facts.body_hash}"
        body = ""
        try:
            parsed = json.loads(self.navigation.get_function_body(function))
            body = parsed.get("body", "") if isinstance(parsed, dict) else ""
        except (json.JSONDecodeError, AttributeError, TypeError):
            body = ""
        if body:
            return f"{function}#{hashlib.sha256(body.encode('utf-8')).hexdigest()}"
        return function

    async def _build_prompts(self, function: str) -> tuple:
        def _build() -> tuple:
            facts = self.data_flow_graph.functions.get(function)
            file = facts.file if facts is not None else ""
            callers = self.data_flow_graph.callers_of(function)
            callees = self.data_flow_graph.callees_of(function)
            accesses = self.data_flow_graph.accesses_by(function)
            return (
                system_prompt(self.navigation.get_tool_descriptions()),
                user_prompt(function, file, callers, callees, accesses),
            )

        return await asyncio.to_thread(_build)

    async def _analyze_one(self, function: str) -> Optional[Dict[str, Any]]:
        system, user = await self._build_prompts(function)

        result = await run_tool_conversation(
            llm_request_fn=self.llm_request_fn,
            rate_limiter=self.rate_limiter,
            system_prompt=system,
            user_prompt=user,
            execute_tool=self.navigation.execute_tool,
            answer_key="contract",
            max_iterations=self.max_tool_iterations,
            final_answer_prompt=final_answer_prompt(),
        )

        self._counter += 1
        await asyncio.to_thread(
            write_conversation_log, self.prompts_dir, self._counter, function, system, result
        )

        if result.answer is None:
            logger.warning(f"Contract analysis failed for {function}: {result.error}")
            return None

        contract = result.answer.get("contract")
        # The analyzed function is known, so the LLM does not have to repeat its name.
        if isinstance(contract, dict):
            contract = {**contract, "function": function}
        errors = validate_contract(contract)
        if errors:
            logger.warning(f"Invalid contract for {function}: {errors}")
            return None
        return contract

    async def _process(
        self, functions: List[str], keys: Dict[str, str], contracts: Dict[str, Dict[str, Any]]
    ) -> None:
        async def handle(function: str) -> None:
            try:
                contract = await self._analyze_one(function)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"Error analyzing contract for {function}: {e}")
                contract = None

            if contract is None:
                self.failed_functions.append(function)
                return

            contracts[function] = contract
            await self._cache.put(keys[function], contract)

        await run_bounded(functions, handle, self.max_workers)

    async def analyze_all(self, functions: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Return a contract for every function in `functions` that has one
        (cache hit or newly analyzed). Functions whose analysis fails twice
        (initial pass plus one retry) are left out and listed in
        `failed_functions`.
        """
        self.failed_functions = []
        contracts: Dict[str, Dict[str, Any]] = {}
        keys: Dict[str, str] = {}
        to_process: List[str] = []

        for function in functions:
            key = await asyncio.to_thread(self._cache_key, function)
            keys[function] = key
            cached = self._cache.get(key)
            if cached is not None:
                contracts[function] = cached
            else:
                to_process.append(function)

        logger.info(f"Contracts: {len(contracts)} reused from cache, {len(to_process)} to analyze")
        if to_process:
            await self._process(to_process, keys, contracts)

        if self.failed_functions:
            retry_functions = list(self.failed_functions)
            self.failed_functions = []
            logger.info(
                f"Retrying {len(retry_functions)} failed contract functions "
                f"after {self.retry_backoff_seconds}s backoff"
            )
            await asyncio.sleep(self.retry_backoff_seconds)
            await self._process(retry_functions, keys, contracts)

        return contracts
