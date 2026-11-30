#!/usr/bin/env python3
"""
External Input Analyzer — async/await parallel LLM analysis to determine
whether functions accept external (untrusted) input.

Sends up to 8 functions per LLM call (batched mode) to reduce total request
count and stay within rate limits. Each function in a batch is assigned a UUID
so responses can be reliably correlated.

Uses cooperative multitasking with asyncio to parallelize LLM requests
while respecting a configurable rate limit.

Each result also names the parameters that carry untrusted data
(`tainted_parameters`), so later steps can follow that specific value.

Output: call_tree_with_sources.json — same schema as call_tree.json with
added `ext_input` and `tainted_parameters` fields on each node.
"""

import asyncio
import json
import re
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import ValidationError as PydanticValidationError

from ..core.constants import (
    EXTERNAL_INPUT_RATE_LIMIT,
    EXTERNAL_INPUT_DEFAULT_WORKERS,
    EXTERNAL_INPUT_MAX_TOOL_ITERATIONS,
    EXTERNAL_INPUT_BATCH_SIZE,
    EXTERNAL_INPUT_TOKEN_BUDGET_RATIO,
    EXTERNAL_INPUT_CHARS_PER_TOKEN,
    LLM_PROVIDER_RATE_WINDOW_SECONDS,
)
from ..llm.rate_limit import AsyncRateLimiter as RateLimiter
from ..llm.tool_protocol import extract_answer_block
from ..core.knowledge import KnowledgeStore
from ..core.lang_util.code_navigation import CodeNavigationServer
from ..utils.log_util import get_logger
from .data_flow import external_input_prompts
from .data_flow.classification_schema import ExternalInputClassification
from .data_flow.knowledge_injection import prior_knowledge_block
from .data_flow.knowledge_toolset import KNOWLEDGE_SUBJECT
from .data_flow.llm_conversation import run_tool_conversation
from .data_flow.worker_pool import run_bounded

logger = get_logger(__name__)

# (ext_input, reason, tainted_parameters)
ExternalInputResult = Tuple[bool, str, List[str]]


class ExternalInputAnalyzer:
    """
    Async analyzer that uses LLM + MCP code navigation tools to determine
    whether each function in a call tree accepts external input.

    Operates in batched mode: sends up to EXTERNAL_INPUT_BATCH_SIZE functions
    per LLM request, with pre-fetched function bodies included inline.
    Each function is tagged with a UUID for reliable response correlation.
    """

    def __init__(
        self,
        mcp_server: CodeNavigationServer,
        llm_request_fn: Callable,
        rate_limit: int = EXTERNAL_INPUT_RATE_LIMIT,
        max_workers: int = EXTERNAL_INPUT_DEFAULT_WORKERS,
        max_tool_iterations: int = EXTERNAL_INPUT_MAX_TOOL_ITERATIONS,
        batch_size: int = EXTERNAL_INPUT_BATCH_SIZE,
        context_window: int = 200_000,
        on_result_callback: Optional[Callable[[str, bool, str, List[str]], None]] = None,
        knowledge_store: Optional[KnowledgeStore] = None,
    ):
        """
        Args:
            mcp_server: CodeNavigationServer instance for tool execution
            llm_request_fn: Async callable(system_prompt, messages) -> str
                            that sends a request to the LLM and returns response text
            rate_limit: Maximum LLM requests per minute
            max_workers: Number of parallel workers
            max_tool_iterations: Max tool-call rounds per function analysis (single-function fallback)
            batch_size: Max functions per batched LLM call (default 8)
            context_window: Model context window in tokens (used for budget calculation)
            on_result_callback: Optional callback(func_name, ext_input, reason, tainted_parameters)
                                called after each function
            knowledge_store: Optional shared `KnowledgeStore`. When given, stored function
                summaries are added to the batch user prompt; no knowledge tools are
                offered and no learnings are stored (classification verdicts are cached
                separately and are not code facts).
        """
        self.mcp_server = mcp_server
        self.llm_request_fn = llm_request_fn
        self.rate_limiter = RateLimiter(max_requests=rate_limit,
                                        window_seconds=LLM_PROVIDER_RATE_WINDOW_SECONDS)
        self.max_workers = max_workers
        self.max_tool_iterations = max_tool_iterations
        self.batch_size = batch_size
        self.context_window = context_window
        self._on_result_callback = on_result_callback
        self.knowledge_store = knowledge_store
        self._results: Dict[str, ExternalInputResult] = {}  # func_name -> (ext_input, reason, tainted_parameters)

    # ─── Token budget estimation ─────────────────────────────────────────

    def _estimate_tokens(self, text: str) -> int:
        """Rough token estimate: 1 token ≈ 4 chars."""
        return len(text) // EXTERNAL_INPUT_CHARS_PER_TOKEN

    def _get_input_token_budget(self) -> int:
        """Max tokens we can spend on prompt input (system + user messages)."""
        return int(self.context_window * EXTERNAL_INPUT_TOKEN_BUDGET_RATIO)

    # ─── Batch prompt building ───────────────────────────────────────────

    def _build_batch_system_prompt(self) -> str:
        return external_input_prompts.batch_system_prompt()

    def _build_batch_user_prompt(self, batch: List[Dict[str, str]]) -> str:
        """Build the user prompt for a batch of functions.

        Args:
            batch: List of dicts with keys: id, function_name, body
        """
        return external_input_prompts.batch_user_prompt(batch)

    # ─── Batch response parsing ──────────────────────────────────────────

    def _parse_batch_response(self, text: str, batch: List[Dict[str, str]]) -> Dict[str, ExternalInputResult]:
        """Parse the LLM batch response and correlate results by UUID.

        Returns dict mapping function_name -> (ext_input, reason, tainted_parameters).
        Functions not found in the response are not included.
        """
        results: Dict[str, ExternalInputResult] = {}

        # Build id -> function_name lookup
        id_to_name = {item['id']: item['function_name'] for item in batch}

        # Extract JSON array from code fence
        pattern = r'```json\s*(\[[\s\S]*?\])\s*```'
        match = re.search(pattern, text)
        if not match:
            # Try without code fence — look for a JSON array
            array_match = re.search(r'\[\s*\{[\s\S]*?\}\s*\]', text)
            if array_match:
                match = array_match
            else:
                logger.warning("Could not find JSON array in batch response")
                return results

        json_text = match.group(1) if hasattr(match, 'group') and match.lastindex else match.group(0)
        try:
            parsed = json.loads(json_text)
        except json.JSONDecodeError as e:
            logger.warning(f"Failed to parse batch response JSON: {e}")
            return results

        if not isinstance(parsed, list):
            logger.warning(f"Batch response is not a list: {type(parsed)}")
            return results

        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            entry_id = entry.get("id", "")
            ext_input = entry.get("ext_input")
            reason = entry.get("reason", "")

            if entry_id not in id_to_name:
                logger.debug(f"Unknown id in batch response: {entry_id}")
                continue
            if not isinstance(ext_input, bool):
                # Try to coerce string "true"/"false"
                if isinstance(ext_input, str):
                    ext_input = ext_input.lower() == "true"
                else:
                    logger.debug(f"Invalid ext_input for {entry_id}: {ext_input}")
                    continue
            if not isinstance(reason, str):
                reason = str(reason)

            func_name = id_to_name[entry_id]
            results[func_name] = (ext_input, reason, _parse_tainted_parameters(entry, ext_input))

        return results

    # ─── Batching logic ──────────────────────────────────────────────────

    def _prefetch_function_bodies(self, function_names: List[str]) -> Dict[str, Optional[str]]:
        """Pre-fetch function bodies from the MCP server for all functions.

        Returns a dict mapping function_name -> body text, where None means
        the source code could not be retrieved (symbol not found, file missing, etc.).
        """
        bodies: Dict[str, Optional[str]] = {}
        for name in function_names:
            raw = self.mcp_server.execute_tool("get_function_body", {"symbol_id": name})
            try:
                parsed = json.loads(raw)
                body = parsed.get("body", "") or None
            except (json.JSONDecodeError, TypeError):
                body = raw if raw else None
            bodies[name] = body
        return bodies

    def _create_batches(self, function_names: List[str], bodies: Dict[str, Optional[str]]) -> List[List[Dict[str, str]]]:
        """Split functions into batches respecting both batch_size and token budget.

        Each batch item is: {id, function_name, body}
        Only includes functions that have available source code (non-None bodies).
        """
        system_prompt = self._build_batch_system_prompt()
        system_tokens = self._estimate_tokens(system_prompt)
        # Reserve tokens for the surrounding prompt structure per function
        per_function_overhead = 50  # tokens for headers, separators, etc.

        token_budget = self._get_input_token_budget() - system_tokens
        if token_budget < 5000:
            token_budget = 5000  # absolute minimum

        batches: List[List[Dict[str, str]]] = []
        current_batch: List[Dict[str, str]] = []
        current_tokens = 0

        for name in function_names:
            body = bodies.get(name)
            if body is None:
                continue
            func_tokens = self._estimate_tokens(body) + per_function_overhead
            short_id = uuid.uuid4().hex[:8]

            # If adding this function would exceed budget, finalize current batch
            if current_batch and (
                len(current_batch) >= self.batch_size
                or current_tokens + func_tokens > token_budget
            ):
                batches.append(current_batch)
                current_batch = []
                current_tokens = 0

            current_batch.append({
                "id": short_id,
                "function_name": name,
                "body": body,
            })
            current_tokens += func_tokens

        if current_batch:
            batches.append(current_batch)

        return batches

    # ─── Batch analysis ──────────────────────────────────────────────────

    async def _analyze_batch(self, batch: List[Dict[str, str]]) -> Dict[str, ExternalInputResult]:
        """Analyze a batch of functions in a single LLM call.

        Returns dict mapping function_name -> (ext_input, reason, tainted_parameters).
        Functions that couldn't be parsed get no entry (will be retried individually).
        """
        system_prompt = self._build_batch_system_prompt()
        user_prompt = self._build_batch_user_prompt(batch)
        summaries = await self._stored_summaries_block(batch)
        if summaries:
            user_prompt = f"{user_prompt}\n\n{summaries}"
        messages = [{"role": "user", "content": user_prompt}]

        await self.rate_limiter.acquire()

        try:
            response_text = await self.llm_request_fn(system_prompt, messages)
        except Exception as e:
            logger.exception(f"LLM batch request failed: {e}")
            return {}

        if not response_text:
            logger.warning("Empty LLM batch response")
            return {}

        results = self._parse_batch_response(response_text, batch)

        # If we got fewer results than expected, log it
        if len(results) < len(batch):
            missing = [item['function_name'] for item in batch if item['function_name'] not in results]
            logger.debug(f"Batch response missing {len(missing)} functions: {missing[:3]}...")

        return results

    async def _stored_summaries_block(self, batch: List[Dict[str, str]]) -> Optional[str]:
        """Prior function summaries for this batch, or None. No tools are offered for this lookup."""
        return await prior_knowledge_block(
            self.knowledge_store, KNOWLEDGE_SUBJECT, (item["function_name"] for item in batch)
        )

    # ─── Single-function fallback (for retry of batch failures) ──────────

    def _build_single_system_prompt(self) -> str:
        return external_input_prompts.single_system_prompt(self.mcp_server.get_tool_descriptions())

    def _build_single_user_prompt(self, function_name: str) -> str:
        return external_input_prompts.single_user_prompt(function_name)

    def _tuple_from_parsed(self, parsed: Optional[Dict[str, Any]]) -> Optional[ExternalInputResult]:
        """Validate a parsed final-answer block against `ExternalInputClassification`, or None if invalid."""
        if parsed is None:
            return None
        try:
            classification = ExternalInputClassification.model_validate(parsed)
        except PydanticValidationError as exc:
            logger.warning(f"Invalid external-input classification output {parsed!r}: {exc}")
            return None
        return (classification.ext_input, classification.reason, classification.tainted_parameters)

    def _extract_final_answer(self, text: str) -> Optional[ExternalInputResult]:
        """Extract the final ext_input verdict from LLM response."""
        return self._tuple_from_parsed(extract_answer_block(text, "ext_input"))

    async def _analyze_single_function(self, function_name: str) -> ExternalInputResult:
        """Analyze a single function using the shared tool-conversation loop (fallback mode)."""
        system_prompt = self._build_single_system_prompt()
        user_prompt = self._build_single_user_prompt(function_name)

        result = await run_tool_conversation(
            llm_request_fn=self.llm_request_fn,
            rate_limiter=self.rate_limiter,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            execute_tool=self.mcp_server.execute_tool,
            answer_key="ext_input",
            max_iterations=self.max_tool_iterations,
            final_answer_prompt=external_input_prompts.final_answer_prompt(),
        )

        answer = self._tuple_from_parsed(result.answer)
        if answer is not None:
            return answer

        reason = result.error or "No answer produced"
        logger.warning(f"Could not get valid answer for {function_name}, defaulting to False: {reason}")
        return (False, reason, [])


    # ─── Worker and orchestration ────────────────────────────────────────

    async def _handle_batch(
        self, batch: List[Dict[str, str]], results: Dict[str, ExternalInputResult], total: int
    ) -> None:
        """Analyze one batch and record its results. Catches its own errors (`run_bounded` contract)."""
        try:
            batch_results = await self._analyze_batch(batch)

            # Record successful results
            for func_name, (ext_input, reason, tainted) in batch_results.items():
                results[func_name] = (ext_input, reason, tainted)
                logger.info(f"  [{len(results)}/{total}] {func_name}: ext_input={ext_input} ({reason})")
                if self._on_result_callback:
                    self._on_result_callback(func_name, ext_input, reason, tainted)

            # Retry missing functions individually (single-function fallback)
            missing_funcs = [
                item['function_name'] for item in batch
                if item['function_name'] not in batch_results
            ]
            for func_name in missing_funcs:
                try:
                    ext_input, reason, tainted = await self._analyze_single_function(func_name)
                    results[func_name] = (ext_input, reason, tainted)
                    logger.info(f"  [{len(results)}/{total}] {func_name}: ext_input={ext_input} ({reason}) [single-retry]")
                    if self._on_result_callback:
                        self._on_result_callback(func_name, ext_input, reason, tainted)
                except Exception as e:
                    logger.exception(f"Single-function retry failed for {func_name}: {e}")
                    results[func_name] = (False, f"Error: {e}", [])

        except Exception as e:
            logger.exception(f"Error analyzing batch: {e}")
            for item in batch:
                results[item['function_name']] = (False, f"Error: {e}", [])

    async def analyze_all(self, function_names: List[str]) -> Dict[str, ExternalInputResult]:
        """
        Analyze all functions using batched LLM calls.

        Pre-fetches all function bodies, groups into batches respecting
        token budget and batch_size, then processes batches in parallel.

        Args:
            function_names: List of function names to analyze

        Returns:
            Dictionary mapping function_name -> (ext_input, reason, tainted_parameters) tuple
        """
        logger.info(f"Starting external input analysis for {len(function_names)} functions "
                    f"(workers={self.max_workers}, rate_limit={self.rate_limiter.max_requests}/{self.rate_limiter.window_seconds}s, "
                    f"batch_size={self.batch_size})")

        # Pre-fetch all function bodies
        logger.info(f"Pre-fetching function bodies for {len(function_names)} functions...")
        bodies = await asyncio.to_thread(self._prefetch_function_bodies, function_names)
        logger.info(f"Pre-fetched {len(bodies)} function bodies")

        # Immediately resolve functions with no source — skip LLM for these
        results: Dict[str, ExternalInputResult] = {}
        for name in function_names:
            if bodies.get(name) is None:
                results[name] = (False, "No source code available in analyzed repo", [])
                if self._on_result_callback:
                    self._on_result_callback(name, False, "No source code available in analyzed repo", [])

        analyzable_count = len(function_names) - len(results)
        if results:
            logger.info(f"Skipped {len(results)} functions with no source code; "
                        f"analyzing {analyzable_count} functions via LLM")

        # Create batches respecting token budget (only functions with source)
        batches = self._create_batches(function_names, bodies)
        logger.info(f"Created {len(batches)} batches (avg {analyzable_count/max(len(batches),1):.1f} functions/batch)")

        total = len(function_names)
        await run_bounded(batches, lambda batch: self._handle_batch(batch, results, total), self.max_workers)
        self._results = results
        logger.info(f"External input analysis complete: "
                    f"{sum(1 for v, _, _ in results.values() if v)}/{len(results)} functions accept external input")
        return results

    def annotate_call_tree(self, call_tree: Dict[str, Any]) -> Dict[str, Any]:
        """
        Annotate a call_tree.json structure with ext_input and tainted_parameters fields.

        Args:
            call_tree: The call tree dict (output of CallTreeGenerator.generate_call_tree())

        Returns:
            New dict with same structure but `ext_input` and `tainted_parameters` added to each node
        """
        def annotate_node(node: Dict[str, Any]) -> Dict[str, Any]:
            func_name = node.get("function", "")
            ext_input, _, tainted = self._results.get(func_name, (False, "", []))
            annotated = {
                "function": func_name,
                "location": node.get("location", []),
                "ext_input": ext_input,
                "tainted_parameters": tainted,
                "children": [annotate_node(child) for child in node.get("children", [])]
            }
            return annotated

        root = call_tree.get("call_tree", {})
        annotated_root = annotate_node(root)

        return {
            "call_tree": annotated_root,
            "metadata": {
                **call_tree.get("metadata", {}),
                "external_input_analysis": {
                    "total_functions_analyzed": len(self._results),
                    "functions_with_external_input": sum(
                        1 for v, _, _ in self._results.values() if v
                    ),
                }
            }
        }


def _parse_tainted_parameters(entry: Dict[str, Any], ext_input: bool) -> List[str]:
    """Read `tainted_parameters` from an LLM result; always empty when ext_input is false."""
    value = entry.get("tainted_parameters")
    if not ext_input or not isinstance(value, list):
        return []
    return [str(name) for name in value if str(name).strip()]
