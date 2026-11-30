#!/usr/bin/env python3
"""
Sink Analyzer — async/await parallel LLM analysis to determine
whether functions are security-relevant data sinks.

A "sink" is any operation where attacker-controlled data has security
impact — code execution, state mutation, privilege change, resource
allocation, etc. This analyzer is OS and programming language agnostic.

Mirrors the architecture of ExternalInputAnalyzer: batched LLM calls,
rate limiting, pre-fetched function bodies, UUID correlation.

Output: data_sinks.json — flat list of functions classified as sinks,
with location and reason.
"""

import asyncio
import json
import re
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import ValidationError as PydanticValidationError

from ..core.constants import (
    SINK_ANALYSIS_RATE_LIMIT,
    SINK_ANALYSIS_DEFAULT_WORKERS,
    SINK_ANALYSIS_MAX_TOOL_ITERATIONS,
    SINK_ANALYSIS_BATCH_SIZE,
    SINK_ANALYSIS_TOKEN_BUDGET_RATIO,
    SINK_ANALYSIS_CHARS_PER_TOKEN,
    LLM_PROVIDER_RATE_WINDOW_SECONDS,
)
from ..llm.rate_limit import AsyncRateLimiter as RateLimiter
from ..llm.tool_protocol import extract_answer_block
from ..core.knowledge import KnowledgeStore
from ..core.lang_util.code_navigation import CodeNavigationServer
from ..utils.log_util import get_logger
from .data_flow import sink_prompts
from .data_flow.classification_schema import SinkClassification
from .data_flow.knowledge_injection import prior_knowledge_block
from .data_flow.knowledge_toolset import KNOWLEDGE_SUBJECT
from .data_flow.llm_conversation import run_tool_conversation
from .data_flow.worker_pool import run_bounded

logger = get_logger(__name__)


class SinkAnalyzer:
    """
    Async analyzer that uses LLM to determine whether each function
    in a call tree is a security-relevant data sink.

    Operates in batched mode: sends up to SINK_ANALYSIS_BATCH_SIZE functions
    per LLM request, with pre-fetched function bodies included inline.
    Each function is tagged with a UUID for reliable response correlation.
    """

    def __init__(
        self,
        mcp_server: CodeNavigationServer,
        llm_request_fn: Callable,
        rate_limit: int = SINK_ANALYSIS_RATE_LIMIT,
        max_workers: int = SINK_ANALYSIS_DEFAULT_WORKERS,
        max_tool_iterations: int = SINK_ANALYSIS_MAX_TOOL_ITERATIONS,
        batch_size: int = SINK_ANALYSIS_BATCH_SIZE,
        context_window: int = 200_000,
        on_result_callback: Optional[Callable[[str, bool, str, str], None]] = None,
        knowledge_store: Optional[KnowledgeStore] = None,
    ):
        """
        Args:
            mcp_server: CodeNavigationServer instance for tool execution
            llm_request_fn: Async callable(system_prompt, messages) -> str
            rate_limit: Maximum LLM requests per minute
            max_workers: Number of parallel workers
            max_tool_iterations: Max tool-call rounds per function (single-function fallback)
            batch_size: Max functions per batched LLM call
            context_window: Model context window in tokens
            on_result_callback: Optional callback(func_name, is_sink, reason, category)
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
        # func_name -> (is_sink, reason, category)
        self._results: Dict[str, Tuple[bool, str, str]] = {}

    # ─── Token budget estimation ─────────────────────────────────────────

    def _estimate_tokens(self, text: str) -> int:
        return len(text) // SINK_ANALYSIS_CHARS_PER_TOKEN

    def _get_input_token_budget(self) -> int:
        return int(self.context_window * SINK_ANALYSIS_TOKEN_BUDGET_RATIO)

    # ─── Batch prompt building ───────────────────────────────────────────

    def _build_batch_system_prompt(self) -> str:
        return sink_prompts.batch_system_prompt()

    def _build_batch_user_prompt(self, batch: List[Dict[str, str]]) -> str:
        return sink_prompts.batch_user_prompt(batch)

    # ─── Batch response parsing ──────────────────────────────────────────

    def _parse_batch_response(self, text: str, batch: List[Dict[str, str]]) -> Dict[str, Tuple[bool, str, str]]:
        """Parse the LLM batch response and correlate results by UUID.

        Returns dict mapping function_name -> (is_sink, reason, category).
        """
        results: Dict[str, Tuple[bool, str, str]] = {}

        id_to_name = {item['id']: item['function_name'] for item in batch}

        pattern = r'```json\s*(\[[\s\S]*?\])\s*```'
        match = re.search(pattern, text)
        if not match:
            array_match = re.search(r'\[\s*\{[\s\S]*?\}\s*\]', text)
            if array_match:
                match = array_match
            else:
                logger.warning("Could not find JSON array in sink batch response")
                return results

        json_text = match.group(1) if hasattr(match, 'group') and match.lastindex else match.group(0)
        try:
            parsed = json.loads(json_text)
        except json.JSONDecodeError as e:
            logger.warning(f"Failed to parse sink batch response JSON: {e}")
            return results

        if not isinstance(parsed, list):
            logger.warning(f"Sink batch response is not a list: {type(parsed)}")
            return results

        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            entry_id = entry.get("id", "")
            is_sink = entry.get("is_sink")
            reason = entry.get("reason", "")
            category = entry.get("category", "none")

            if entry_id not in id_to_name:
                logger.debug(f"Unknown id in sink batch response: {entry_id}")
                continue
            if not isinstance(is_sink, bool):
                if isinstance(is_sink, str):
                    is_sink = is_sink.lower() == "true"
                else:
                    logger.debug(f"Invalid is_sink for {entry_id}: {is_sink}")
                    continue
            if not isinstance(reason, str):
                reason = str(reason)
            if not isinstance(category, str):
                category = str(category) if category else "none"

            func_name = id_to_name[entry_id]
            results[func_name] = (is_sink, reason, category)

        return results

    # ─── Batching logic ──────────────────────────────────────────────────

    def _prefetch_function_bodies(self, function_names: List[str]) -> Dict[str, str]:
        bodies: Dict[str, str] = {}
        for name in function_names:
            raw = self.mcp_server.execute_tool("get_function_body", {"symbol_id": name})
            try:
                parsed = json.loads(raw)
                body = parsed.get("body", "")
                if not body and "error" in parsed:
                    body = f"[Error: {parsed['error']}]"
            except (json.JSONDecodeError, TypeError):
                body = raw if raw else "[No source available]"
            bodies[name] = body
        return bodies

    def _create_batches(self, function_names: List[str], bodies: Dict[str, str]) -> List[List[Dict[str, str]]]:
        system_prompt = self._build_batch_system_prompt()
        system_tokens = self._estimate_tokens(system_prompt)
        per_function_overhead = 50

        token_budget = self._get_input_token_budget() - system_tokens
        if token_budget < 5000:
            token_budget = 5000

        batches: List[List[Dict[str, str]]] = []
        current_batch: List[Dict[str, str]] = []
        current_tokens = 0

        for name in function_names:
            body = bodies.get(name, "[No source available]")
            func_tokens = self._estimate_tokens(body) + per_function_overhead
            short_id = uuid.uuid4().hex[:8]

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

    async def _analyze_batch(self, batch: List[Dict[str, str]]) -> Dict[str, Tuple[bool, str, str]]:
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
            logger.exception(f"LLM sink batch request failed: {e}")
            return {}

        if not response_text:
            logger.warning("Empty LLM sink batch response")
            return {}

        results = self._parse_batch_response(response_text, batch)

        if len(results) < len(batch):
            missing = [item['function_name'] for item in batch if item['function_name'] not in results]
            logger.debug(f"Sink batch response missing {len(missing)} functions: {missing[:3]}...")

        return results

    async def _stored_summaries_block(self, batch: List[Dict[str, str]]) -> Optional[str]:
        """Prior function summaries for this batch, or None. No tools are offered for this lookup."""
        return await prior_knowledge_block(
            self.knowledge_store, KNOWLEDGE_SUBJECT, (item["function_name"] for item in batch)
        )

    # ─── Single-function fallback ────────────────────────────────────────

    def _build_single_system_prompt(self) -> str:
        return sink_prompts.single_system_prompt(self.mcp_server.get_tool_descriptions())

    def _build_single_user_prompt(self, function_name: str) -> str:
        return sink_prompts.single_user_prompt(function_name)

    def _tuple_from_parsed(self, parsed: Optional[Dict[str, Any]]) -> Optional[Tuple[bool, str, str]]:
        """Validate a parsed final-answer block against `SinkClassification`, or None if invalid."""
        if parsed is None:
            return None
        try:
            classification = SinkClassification.model_validate(parsed)
        except PydanticValidationError as exc:
            logger.warning(f"Invalid sink classification output {parsed!r}: {exc}")
            return None
        return (classification.is_sink, classification.reason, classification.category)

    def _extract_final_answer(self, text: str) -> Optional[Tuple[bool, str, str]]:
        return self._tuple_from_parsed(extract_answer_block(text, "is_sink"))

    async def _analyze_single_function(self, function_name: str) -> Tuple[bool, str, str]:
        system_prompt = self._build_single_system_prompt()
        user_prompt = self._build_single_user_prompt(function_name)

        result = await run_tool_conversation(
            llm_request_fn=self.llm_request_fn,
            rate_limiter=self.rate_limiter,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            execute_tool=self.mcp_server.execute_tool,
            answer_key="is_sink",
            max_iterations=self.max_tool_iterations,
            final_answer_prompt=sink_prompts.final_answer_prompt(),
        )

        answer = self._tuple_from_parsed(result.answer)
        if answer is not None:
            return answer

        reason = result.error or "No answer produced"
        logger.warning(f"Could not get valid answer for {function_name}, defaulting to False: {reason}")
        return (False, reason, "none")


    # ─── Worker and orchestration ────────────────────────────────────────

    async def _handle_batch(
        self, batch: List[Dict[str, str]], results: Dict[str, Tuple[bool, str, str]], total: int
    ) -> None:
        """Analyze one batch and record its results. Catches its own errors (`run_bounded` contract)."""
        try:
            batch_results = await self._analyze_batch(batch)

            for func_name, (is_sink, reason, category) in batch_results.items():
                results[func_name] = (is_sink, reason, category)
                logger.info(f"  [{len(results)}/{total}] {func_name}: is_sink={is_sink} [{category}] ({reason})")
                if self._on_result_callback:
                    self._on_result_callback(func_name, is_sink, reason, category)

            missing_funcs = [
                item['function_name'] for item in batch
                if item['function_name'] not in batch_results
            ]
            for func_name in missing_funcs:
                try:
                    is_sink, reason, category = await self._analyze_single_function(func_name)
                    results[func_name] = (is_sink, reason, category)
                    logger.info(f"  [{len(results)}/{total}] {func_name}: is_sink={is_sink} [{category}] ({reason}) [single-retry]")
                    if self._on_result_callback:
                        self._on_result_callback(func_name, is_sink, reason, category)
                except Exception as e:
                    logger.exception(f"Single-function retry failed for {func_name}: {e}")
                    results[func_name] = (False, f"Error: {e}", "none")

        except Exception as e:
            logger.exception(f"Error analyzing sink batch: {e}")
            for item in batch:
                results[item['function_name']] = (False, f"Error: {e}", "none")

    async def analyze_all(self, function_names: List[str]) -> Dict[str, Tuple[bool, str, str]]:
        """
        Analyze all functions for sink classification using batched LLM calls.

        Returns:
            Dictionary mapping function_name -> (is_sink, reason, category) tuple
        """
        logger.info(f"Starting sink analysis for {len(function_names)} functions "
                    f"(workers={self.max_workers}, rate_limit={self.rate_limiter.max_requests}/{self.rate_limiter.window_seconds}s, "
                    f"batch_size={self.batch_size})")

        logger.info(f"Pre-fetching function bodies for {len(function_names)} functions...")
        bodies = await asyncio.to_thread(self._prefetch_function_bodies, function_names)
        logger.info(f"Pre-fetched {len(bodies)} function bodies")

        batches = self._create_batches(function_names, bodies)
        logger.info(f"Created {len(batches)} batches (avg {len(function_names)/max(len(batches),1):.1f} functions/batch)")

        results: Dict[str, Tuple[bool, str, str]] = {}
        total = len(function_names)
        await run_bounded(batches, lambda batch: self._handle_batch(batch, results, total), self.max_workers)
        self._results = results
        sink_count = sum(1 for v, _, _ in results.values() if v)
        logger.info(f"Sink analysis complete: {sink_count}/{len(results)} functions are sinks")
        return results

    def annotate_call_tree(self, call_tree: Dict[str, Any]) -> Dict[str, Any]:
        """
        Annotate a call_tree structure with is_sink fields.

        Returns:
            New dict with `is_sink`, `sink_category` added to each node.
        """
        def annotate_node(node: Dict[str, Any]) -> Dict[str, Any]:
            func_name = node.get("function", "")
            result = self._results.get(func_name, (False, "", "none"))
            is_sink, reason, category = result
            annotated = dict(node)
            annotated["is_sink"] = is_sink
            annotated["sink_category"] = category
            annotated["children"] = [annotate_node(child) for child in node.get("children", [])]
            return annotated

        root = call_tree.get("call_tree", {})
        annotated_root = annotate_node(root)

        return {
            "call_tree": annotated_root,
            "metadata": {
                **call_tree.get("metadata", {}),
                "sink_analysis": {
                    "total_functions_analyzed": len(self._results),
                    "functions_classified_as_sinks": sum(
                        1 for v, _, _ in self._results.values() if v
                    ),
                }
            }
        }
