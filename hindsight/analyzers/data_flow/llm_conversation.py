"""
One LLM conversation with tool calls, shared by the data-flow LLM phases
(internal-flow contracts/logic-checks/verification, flow vulnerability,
and the sink / external-input single-function fallback).

The protocol matches the security analyzers: the LLM answers with JSON
embedded in its response text (optionally fenced in ```json blocks). A block
with a `"tool"` key is a tool request; the block that holds the phase's
answer key (for example `"contract"`, `"findings"` or `"is_sink"`) is the
final answer. Both are found with the shared, string-aware scanner in
`hindsight.llm.tool_protocol` / `hindsight.llm.json_extract`, so a `}` inside
a string argument cannot split a tool call or final answer apart. Tool
results go back as one user message. After `max_iterations` turns without an
answer, the LLM is asked once more for a final answer.
"""

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from ...llm.tool_protocol import extract_answer_block, extract_tool_requests
from ...utils.file_util import write_file
from ...utils.log_util import get_logger

LLMRequestFn = Callable[[str, List[Dict[str, str]]], Awaitable[str]]
ToolExecutor = Callable[[str, Dict[str, Any]], str]

logger = get_logger(__name__)


@dataclass
class ConversationResult:
    """The final answer block (None if the conversation failed) and every turn sent."""

    answer: Optional[Dict[str, Any]]
    turns: List[Dict[str, str]] = field(default_factory=list)
    error: str = ""


async def run_tool_conversation(
    *,
    llm_request_fn: LLMRequestFn,
    rate_limiter: Any,
    system_prompt: str,
    user_prompt: str,
    execute_tool: ToolExecutor,
    answer_key: str,
    max_iterations: int,
    final_answer_prompt: str,
) -> ConversationResult:
    """
    Run the conversation until the LLM returns a block with `answer_key`.

    Tool calls run in a worker thread (they read source files). LLM errors and
    empty responses end the conversation with `answer=None`;
    `asyncio.CancelledError` propagates.
    """
    messages: List[Dict[str, str]] = [{"role": "user", "content": user_prompt}]
    result = ConversationResult(answer=None)

    for _ in range(max_iterations):
        response = await _request(llm_request_fn, rate_limiter, system_prompt, messages, result)
        if response is None:
            return result

        answer = extract_answer_block(response, answer_key)
        tool_calls = [call for call in extract_tool_requests(response) if answer_key not in call.args]
        if not tool_calls:
            if answer is None:
                result.error = "No final answer or tool request in LLM response"
            result.answer = answer
            return result

        messages.append({"role": "assistant", "content": response})
        tool_results = []
        for call in tool_calls:
            output = await asyncio.to_thread(execute_tool, call.name, call.args)
            tool_results.append(f"[TOOL_RESULT: {call.name}]\n{output}")
        messages.append({"role": "user", "content": "\n\n".join(tool_results)})

    messages.append({"role": "user", "content": final_answer_prompt})
    response = await _request(llm_request_fn, rate_limiter, system_prompt, messages, result)
    if response is not None:
        result.answer = extract_answer_block(response, answer_key)
        if result.answer is None:
            result.error = "No final answer after the final-answer request"
    return result


async def _request(
    llm_request_fn: LLMRequestFn,
    rate_limiter: Any,
    system_prompt: str,
    messages: List[Dict[str, str]],
    result: ConversationResult,
) -> Optional[str]:
    """Send one request; record the turn. Return None (and set `result.error`) on failure."""
    await rate_limiter.acquire()
    try:
        response = await llm_request_fn(system_prompt, messages)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.exception(f"LLM request failed: {e}")
        result.turns.append({"user_content": messages[-1]["content"], "response": f"[ERROR] {e}"})
        result.error = f"LLM request failed: {e}"
        return None
    result.turns.append({"user_content": messages[-1]["content"], "response": response or ""})
    if not response:
        result.error = "Empty LLM response"
        return None
    return response


def write_conversation_log(
    prompts_dir: Optional[str],
    counter: int,
    title: str,
    system_prompt: str,
    result: ConversationResult,
) -> Optional[str]:
    """Write one conversation as Markdown to `<prompts_dir>/<counter>_<title>.md`; return the path."""
    if not prompts_dir:
        return None
    safe_title = re.sub(r"[^a-zA-Z0-9_]", "_", title)[:80]
    path = os.path.join(prompts_dir, f"{counter:04d}_{safe_title}.md")
    parts = [f"# {title}\n", f"**Written:** {time.strftime('%Y-%m-%d %H:%M:%S')}\n"]
    if result.error:
        parts.append(f"**Error:** {result.error}\n")
    parts.append(f"## System Prompt\n\n```\n{system_prompt}\n```\n")
    for number, turn in enumerate(result.turns, 1):
        parts.append(f"## Turn {number}\n\n### USER\n\n```\n{turn['user_content']}\n```\n")
        parts.append(f"### ASSISTANT\n\n```\n{turn['response']}\n```\n")
    parts.append(f"## Final Answer\n\n```json\n{json.dumps(result.answer, indent=2)}\n```\n")
    return path if write_file(path, "\n".join(parts)) else None
