"""Iterative LLM runner.

Drives one stage's tool-using LLM conversation to completion. Each iteration:

  1. POST the conversation to the model.
  2. Extract any JSON-embedded tool requests from the response text.
  3. If there are tool requests → execute them all concurrently
     (`asyncio.gather`) and append each result as a `[TOOL_RESULT]` user
     message, then loop.
  4. Otherwise → ask the stage's extractor to find its JSON shape. If found
     and valid, return it. If not, append the stage's fallback guidance and
     loop.

Two safety hatches:
  - At `SOFT_REMINDER_ITERATION` (or 80% of `max_iterations` if smaller), inject
    a soft reminder so the model knows to wrap up.
  - On the final iteration, inject a critical-final-iteration message that
    forbids more tool calls.

Tool execution runs through a `ToolExecutor` callable so this module does not
depend on `hindsight.llm.tools` directly — `pipeline_code` etc. can supply
either the new `ToolRegistry` or a shim that wraps the legacy `Tools` class.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, FrozenSet, Optional, Protocol

from hindsight.core.constants import MAX_TOOL_ITERATIONS, SOFT_REMINDER_ITERATION
from hindsight.core.prompts.prompt_files import read_prompt_file
from hindsight.utils.log_util import get_logger

from .client import AsyncLLMClient, LLMResponse
from .conversation import ConversationState
from .errors import LLMError
from .logger import ConversationLogger
from .output_models import apply_output_model, describe_output_model_error
from .stages import StageSpec
from .tool_protocol import ToolCall, extract_tool_requests

logger = get_logger(__name__)

# Loaded once at import time — these nudges never change at runtime, so
# there is no need to read the files again on every iteration.
_FINAL_ITERATION_NUDGE = read_prompt_file("shared/finalIterationNudge.md")
_SOFT_REMINDER_NUDGE = read_prompt_file("shared/softReminderNudge.md")


class ToolExecutor(Protocol):
    """Anything that can run a `ToolCall` by name.

    Concrete implementations live in `hindsight.llm.tools.registry.ToolRegistry`;
    pipelines may also pass a thin adapter wrapping the legacy `Tools` instance.
    """

    async def execute(self, call: ToolCall, *, allowed: FrozenSet[str]) -> str:  # pragma: no cover - Protocol
        ...


TokenUsageCallback = Callable[[LLMResponse, int], None]


# Tool names that hit the shared knowledge store. If any of these appear in
# the same turn as a file-reading tool, we execute the knowledge lookups first
# and defer the reads — Janus-style — so cache hits can short-circuit the
# corresponding reads without spending an extra LLM turn.
_KB_LOOKUP_TOOLS = frozenset({"lookup_knowledge"})

# Tool names whose results we're happy to defer when a knowledge lookup is
# also requested in the same turn. Reads on the file system are exactly the
# kind of work a cache hit is meant to avoid; grep/list are cheap and don't
# usually gate on the knowledge lookup outcome, so leave them alone.
_KB_DEFERRABLE_READ_TOOLS = frozenset({
    "readFile",
    "getFileContent",
    "getFileContentByLines",
    "getImplementation",
    "getSummaryOfFile",
})


@dataclass
class IterationOutcome:
    """Result of one full stage run."""

    value: Optional[Any]           # parsed, validated JSON value on success; last assistant text on soft failure
    iterations: int
    input_tokens: int
    output_tokens: int
    error: Optional[str] = None
    dropped_items: int = 0          # individually invalid list items dropped by `stage.output_model` (e.g. `IssueList`)


def coerce_outcome_value(value: Optional[Any]) -> Any:
    """Normalize an `IterationOutcome.value` to a parsed JSON value.

    On the success path `value` is already the stage's parsed, validated
    object — returned as-is. On the max-iterations soft-failure path it's the
    model's raw, un-extracted text; this makes one `json.loads` attempt at it,
    propagating `JSONDecodeError` the same way a direct `json.loads` call
    would so existing callers' error handling is unchanged.
    """
    return json.loads(value) if isinstance(value, str) else value


class IterativeRunner:
    """Async tool-using LLM loop with stage-specific JSON shape enforcement."""

    def __init__(
        self,
        client: AsyncLLMClient,
        *,
        conversation_logger: Optional[ConversationLogger] = None,
    ):
        self._client = client
        self._logger = conversation_logger

    async def run(
        self,
        stage: StageSpec,
        *,
        user_prompt: str,
        tools: Optional[ToolExecutor] = None,
        context_info: str = "",
        token_callback: Optional[TokenUsageCallback] = None,
        max_iterations: Optional[int] = None,
    ) -> IterationOutcome:
        """Drive `stage` to completion and return the validated JSON value.

        Returns `IterationOutcome.value == None` only on hard API failure;
        on max-iterations-exhausted the last assistant text (a `str`, not yet
        parsed) is returned so the caller can decide whether to retry or
        surface a soft failure.
        """
        max_iters = max_iterations if max_iterations is not None else stage.max_iterations or MAX_TOOL_ITERATIONS
        soft_reminder_at = (
            SOFT_REMINDER_ITERATION
            if max_iters >= SOFT_REMINDER_ITERATION
            else int(max_iters * 0.8)
        )
        tools_enabled = tools is not None and bool(stage.supported_tools)

        state = ConversationState()
        state.set_system_prompt(stage.system_prompt)
        state.set_original_request(user_prompt)
        state.add_user(user_prompt)

        conversation = (
            self._logger.start_conversation(
                stage.name, context_info, stage.system_prompt
            )
            if self._logger is not None
            else None
        )

        total_input = 0
        total_output = 0
        total_dropped = 0
        iteration = 0
        last_text: Optional[str] = None

        try:
            while iteration < max_iters:
                iteration += 1
                logger.info(f"[{stage.name}] Iteration {iteration}/{max_iters}")

                self._inject_iteration_guidance(
                    state,
                    iteration=iteration,
                    max_iters=max_iters,
                    soft_reminder_at=soft_reminder_at,
                    tools_enabled=tools_enabled,
                    stage_name=stage.name,
                )

                messages = state.as_payload()
                try:
                    response = await self._client.send(
                        system_prompt=stage.system_prompt,
                        messages=messages,
                        enable_system_cache=True,
                        cache_ttl="1h",
                    )
                except LLMError as exc:
                    logger.error(f"[{stage.name}] API error in iteration {iteration}: {exc}")
                    if self._logger is not None and conversation is not None:
                        self._logger.record_turn(conversation, messages, {"error": str(exc)})
                    return IterationOutcome(
                        value=None,
                        iterations=iteration,
                        input_tokens=total_input,
                        output_tokens=total_output,
                        error=str(exc),
                    )

                if self._logger is not None and conversation is not None:
                    self._logger.record_turn(conversation, messages, response.raw)
                if token_callback is not None:
                    try:
                        token_callback(response, iteration)
                    except Exception as exc:
                        logger.debug(f"[{stage.name}] token_callback raised: {exc}")
                total_input += response.input_tokens
                total_output += response.output_tokens

                assistant_text = response.text
                last_text = assistant_text
                logger.info(f"[{stage.name}] Received response: {len(assistant_text)} chars")

                tool_calls = extract_tool_requests(assistant_text) if tools_enabled else []

                if tool_calls and tools_enabled:
                    state.add_assistant(assistant_text)
                    executed_calls, deferred_reads = _split_lookups_first(tool_calls)
                    if deferred_reads:
                        logger.info(
                            f"[{stage.name}] Iteration {iteration}: dispatching "
                            f"{len(executed_calls)} lookup(s); deferring "
                            f"{len(deferred_reads)} read(s) until the LLM sees the lookup results"
                        )
                    else:
                        logger.info(
                            f"[{stage.name}] Iteration {iteration}: dispatching "
                            f"{len(executed_calls)} tool request(s) concurrently"
                        )
                    results = await _execute_tools_concurrently(
                        executed_calls, tools, allowed=stage.supported_tools  # type: ignore[arg-type]
                    )
                    for idx, (call, result) in enumerate(zip(executed_calls, results)):
                        tool_id = call.make_id(iteration, idx)
                        state.add_tool_result(tool_id, result)
                        logger.info(f"[{stage.name}] Tool result added for {call.name} (id: {tool_id})")
                    if deferred_reads:
                        deferred_names = ", ".join(
                            f"{c.name}({_short_target(c)})" for c in deferred_reads
                        )
                        state.add_user(
                            "NOTE: Executed your `lookup_knowledge` call(s) first and deferred the "
                            f"following read(s) so you can decide whether they're still needed after "
                            f"seeing the lookup results: {deferred_names}. "
                            "If a lookup returned a fresh matching entry, use its summary instead of "
                            "re-issuing the read. If a lookup returned `[]` or a stale entry, re-issue "
                            "the read in your next turn."
                        )
                    continue

                # No tool calls — try to extract the stage's expected JSON.
                state.add_assistant(assistant_text)
                extracted = stage.extract_json(assistant_text)
                validation_reason: Optional[str] = None
                has_valid_json = False

                if extracted is not None:
                    # Don't accept stray tool-call JSON as the final answer.
                    if isinstance(extracted, dict) and "tool" in extracted:
                        validation_reason = (
                            "your response was a single tool-call JSON object instead of a final structured answer"
                        )
                    elif stage.validate_json(extracted):
                        has_valid_json = True
                        if stage.output_model is not None:
                            extracted, dropped = apply_output_model(stage.output_model, extracted)
                            total_dropped += dropped
                    elif stage.output_model is not None:
                        validation_reason = describe_output_model_error(stage.output_model, extracted)
                        logger.info(f"[{stage.name}] JSON failed shape validator — {validation_reason}")
                    else:
                        validation_reason = _describe_validation_failure(extracted)
                        logger.info(f"[{stage.name}] JSON failed shape validator — {validation_reason}")
                else:
                    validation_reason = "no JSON object or array was found in your response"

                if has_valid_json:
                    logger.info(f"[{stage.name}] Analysis complete with valid JSON in iteration {iteration}")
                    return IterationOutcome(
                        value=extracted,
                        iterations=iteration,
                        input_tokens=total_input,
                        output_tokens=total_output,
                        dropped_items=total_dropped,
                    )

                if iteration >= max_iters:
                    logger.info(f"[{stage.name}] Analysis complete (max iterations reached)")
                    return IterationOutcome(
                        value=assistant_text,
                        iterations=iteration,
                        input_tokens=total_input,
                        output_tokens=total_output,
                    )

                guidance = stage.fallback_guidance(validation_reason)
                state.add_user(guidance)
                logger.info(f"[{stage.name}] No structured output, continuing iteration {iteration + 1}")

            # Loop exit (defensive — covered by the iteration>=max_iters branch above).
            return IterationOutcome(
                value=last_text,
                iterations=iteration,
                input_tokens=total_input,
                output_tokens=total_output,
            )
        finally:
            if self._logger is not None and conversation is not None:
                # Finalize the markdown transcript regardless of success path.
                self._logger.finalize(conversation, final_result=last_text)

    # ------------------------------------------------------------------
    # Iteration guidance — soft reminder + final-iteration forcing
    # ------------------------------------------------------------------

    @staticmethod
    def _inject_iteration_guidance(
        state: ConversationState,
        *,
        iteration: int,
        max_iters: int,
        soft_reminder_at: int,
        tools_enabled: bool,
        stage_name: str,
    ) -> None:
        if iteration == max_iters and tools_enabled:
            state.add_user(_FINAL_ITERATION_NUDGE)
            logger.info(f"[{stage_name}] Final iteration - injected forcing guidance")
        elif iteration == soft_reminder_at and tools_enabled:
            state.add_user(_SOFT_REMINDER_NUDGE)
            logger.info(f"[{stage_name}] Soft reminder injected at iteration {iteration}")


async def _execute_tools_concurrently(
    calls: list[ToolCall],
    tools: ToolExecutor,
    *,
    allowed: FrozenSet[str],
) -> list[str]:
    """Run all tool calls from one iteration concurrently.

    A tool error becomes a string result rather than propagating — the LLM
    sees the error in its next turn and can react. This matches the legacy
    sync behavior where `Tools.execute_tool_use` always returned a string.
    """
    import asyncio

    async def _safe_execute(call: ToolCall) -> str:
        try:
            return await tools.execute(call, allowed=allowed)
        except Exception as exc:  # noqa: BLE001 - intentionally broad: feed back to LLM
            logger.error(f"Tool '{call.name}' raised: {exc}")
            return f"Error executing tool '{call.name}': {exc}"

    return await asyncio.gather(*[_safe_execute(c) for c in calls])


def _split_lookups_first(
    tool_calls: list[ToolCall],
) -> tuple[list[ToolCall], list[ToolCall]]:
    """When a turn mixes `lookup_knowledge` with a deferrable read tool
    (`readFile`, `getFileContentByLines`, `getImplementation`, `getSummaryOfFile`,
    `getFileContent`), execute only the non-read calls (lookups plus anything
    else the LLM asked for) and defer the reads. Cache hits then short-circuit
    the reads without spending an extra LLM turn.

    Returns `(to_execute_now, deferred_reads)`. When there's no such mix,
    everything goes in the first list and the second is empty.
    """
    has_lookup = any(c.name in _KB_LOOKUP_TOOLS for c in tool_calls)
    has_deferrable_read = any(c.name in _KB_DEFERRABLE_READ_TOOLS for c in tool_calls)
    if not (has_lookup and has_deferrable_read):
        return tool_calls, []
    to_execute = [c for c in tool_calls if c.name not in _KB_DEFERRABLE_READ_TOOLS]
    deferred = [c for c in tool_calls if c.name in _KB_DEFERRABLE_READ_TOOLS]
    return to_execute, deferred


def _short_target(call: ToolCall) -> str:
    """Best-effort short label of what a call is reading, for the deferred-reads
    note back to the LLM. Falls back to an empty string when nothing useful
    is on the call."""
    for key in ("path", "file_path", "file", "filePath", "name"):
        value = call.args.get(key) if isinstance(call.args, dict) else None
        if isinstance(value, str) and value:
            return value
    return ""


def _describe_validation_failure(parsed: Any) -> str:
    """Build a short human-readable description of a shape-validation failure.

    Used in the fallback guidance so the LLM is told exactly what was wrong.
    Mirrors `BaseIterativeAnalyzer._describe_validation_failure`.
    """
    if isinstance(parsed, dict):
        top_keys = list(parsed.keys())[:8]
        return f"got a JSON dict with top-level keys {top_keys} that did not match the required schema"
    if isinstance(parsed, list):
        first_item_type = type(parsed[0]).__name__ if parsed else "empty"
        return (
            f"got a JSON list with {len(parsed)} items (first item type: {first_item_type}) "
            "that did not match the required schema"
        )
    return f"got a JSON value of type {type(parsed).__name__} instead of the expected object/array shape"
