"""Renders one spindump thread into the text the LLM stages consume.

The analogue of `TraceAnalysisPromptBuilder`, but much smaller: there is no
hotspot-JSON schema to normalize, just a frame tree with sample counts.

Four outputs, each with one consumer:

    build_thread_prompt   → the Stage Sa user prompt
    thread_signature      → the `AnalyzedRecordsRegistry` cache key and the
                            report's `Callstack` field
    extract_symbol_hints  → grep seeds handed to the LLM
    thread_display_data   → each issue's `original_callstack`, which
                            `enhanced_report_generator.extract_callstack_data`
                            already consumes to build the callstack overlay

`thread_signature` deliberately excludes volatile fields (addresses,
`last ran Ns ago`, sample counts) so re-running against a fresh spindump of
the same workload hits the cache instead of re-analyzing identical stacks.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .frame_file_resolver import is_system_binary
from .spindump_parser import SpindumpFrame, SpindumpProcess, SpindumpThread

# How many frames deep the rendered tree goes before truncating. Real threads
# reach depth 90+; past ~40 the tail is almost always kernel plumbing.
MAX_RENDER_DEPTH = 60


class SpindumpPromptBuilder:
    """Stateless renderer — every method is a pure function of its arguments."""

    # ------------------------------------------------------------------
    # Stage Sa prompt
    # ------------------------------------------------------------------

    @staticmethod
    def build_thread_prompt(process: SpindumpProcess, thread: SpindumpThread) -> str:
        """Render the process facts + the thread's indented frame tree.

        Sample counts and branch structure are preserved verbatim: they are
        how the model decides which subtree is hot.
        """
        lines: List[str] = ["## Process", ""]
        lines.append(f"- Name: {process.name}")
        lines.append(f"- PID: {process.pid}")
        if process.identifier:
            lines.append(f"- Bundle identifier: {process.identifier}")
        if process.path:
            lines.append(f"- Path: {process.path}")
        if process.num_samples is not None:
            lines.append(f"- Samples taken: {process.num_samples}")
        if process.cpu_time_seconds is not None:
            lines.append(f"- CPU time: {process.cpu_time_seconds}s")
        if process.suspended:
            lines.append("- State: suspended at sample time")

        lines.extend(["", "## Thread", ""])
        lines.append(f"- Thread id: {thread.tid}")
        if thread.name:
            lines.append(f"- Thread name: {thread.name}")
        if thread.dispatch_queue:
            lines.append(f"- Dispatch queue: {thread.dispatch_queue}")
        lines.append(f"- Samples in this thread: {thread.samples}")
        if thread.priority is not None:
            lines.append(f"- Priority: {thread.priority}")
        if thread.cpu_time_seconds is not None:
            lines.append(f"- CPU time: {thread.cpu_time_seconds}s")
        if thread.last_ran_seconds_ago is not None:
            lines.append(f"- Last ran: {thread.last_ran_seconds_ago}s before the sample ended")

        lines.extend(
            [
                "",
                "## Callstack tree",
                "",
                "Each line is `<samples>  <symbol> (<binary>)`. Indentation is the call "
                "depth; sibling lines are branch points. A leading `*` marks a kernel "
                "frame.",
                "",
                "```",
            ]
        )
        for root in thread.root_frames:
            lines.extend(SpindumpPromptBuilder._render_frame(root))
        lines.append("```")
        return "\n".join(lines) + "\n"

    @staticmethod
    def _render_frame(root: SpindumpFrame) -> List[str]:
        """Render one frame subtree, indented by depth.

        Iterative — real spindump stacks reach 650+ frames deep, past the
        interpreter's recursion limit.
        """
        out: List[str] = []
        stack: List[Tuple[SpindumpFrame, int]] = [(root, 0)]
        truncated = False
        while stack:
            frame, indent = stack.pop()
            if indent > MAX_RENDER_DEPTH:
                truncated = True
                continue
            prefix = "  " * indent
            kernel = "*" if frame.is_kernel else ""
            binary = f" ({frame.binary})" if frame.binary else ""
            tail = f" {frame.tail}" if frame.tail else ""
            out.append(f"{prefix}{kernel}{frame.samples}  {frame.symbol}{binary}{tail}")
            stack.extend((child, indent + 1) for child in reversed(frame.children))
        if truncated:
            out.append(f"{'  ' * MAX_RENDER_DEPTH}… (deeper frames omitted)")
        return out

    # ------------------------------------------------------------------
    # Cache key / report Callstack field
    # ------------------------------------------------------------------

    @staticmethod
    def thread_signature(process: SpindumpProcess, thread: SpindumpThread) -> str:
        """One-frame-per-line canonical text, stable across volatile fields.

        Addresses, `last ran Ns ago`, and sample counts all change between two
        spindumps of the same workload; none of them appear here. The result
        is the `AnalyzedRecordsRegistry` key and the report's `Callstack`.
        """
        lines = [f"{process.name} [{process.pid}] thread {thread.tid}"]
        for root in thread.root_frames:
            lines.extend(SpindumpPromptBuilder._signature_lines(root))
        return "\n".join(lines)

    @staticmethod
    def _signature_lines(root: SpindumpFrame) -> List[str]:
        out: List[str] = []
        stack: List[Tuple[SpindumpFrame, int]] = [(root, 0)]
        while stack:
            frame, indent = stack.pop()
            binary = f" ({frame.binary})" if frame.binary else ""
            out.append(f"{'  ' * indent}{frame.symbol}{binary}")
            stack.extend((child, indent + 1) for child in reversed(frame.children))
        return out

    # ------------------------------------------------------------------
    # Grep seeds
    # ------------------------------------------------------------------

    @staticmethod
    def extract_symbol_hints(thread: SpindumpThread, *, limit: int = 40) -> Tuple[str, ...]:
        """De-duplicated non-`???`, non-system symbols, in first-seen order.

        These point the LLM's grep at product code; frames from OS-shipped
        binaries are excluded because grepping the repo for `CFRunLoopRun`
        wastes a tool call.
        """
        hints: List[str] = []
        seen = set()
        for frame in thread.walk_frames():
            if frame.is_kernel or is_system_binary(frame.binary):
                continue
            if not frame.is_symbolicated:
                continue
            symbol = frame.symbol.strip()
            if not symbol or symbol in seen:
                continue
            seen.add(symbol)
            hints.append(symbol)
            if len(hints) >= limit:
                break
        return tuple(hints)

    # ------------------------------------------------------------------
    # Report payload
    # ------------------------------------------------------------------

    @staticmethod
    def thread_display_data(
        process: SpindumpProcess, thread: SpindumpThread
    ) -> Dict[str, Any]:
        """Structured payload attached to each issue as `original_callstack`."""
        return {
            "process_name": process.name,
            "pid": process.pid,
            "process_path": process.path,
            "identifier": process.identifier,
            "thread_id": thread.tid,
            "thread_name": thread.name,
            "dispatch_queue": thread.dispatch_queue,
            "thread_label": thread.label,
            "sample_count": thread.samples,
            "priority": thread.priority,
            "cpu_time_seconds": thread.cpu_time_seconds,
            "last_ran_seconds_ago": thread.last_ran_seconds_ago,
            "frames": [
                SpindumpPromptBuilder._frame_to_dict(root) for root in thread.root_frames
            ],
        }

    @staticmethod
    def _frame_to_dict(root: SpindumpFrame) -> Dict[str, Any]:
        """Serialize a frame subtree. Iterative post-order (deep stacks)."""
        built: Dict[int, Dict[str, Any]] = {}
        stack: List[Tuple[SpindumpFrame, bool]] = [(root, False)]
        while stack:
            frame, children_done = stack.pop()
            if children_done:
                built[id(frame)] = {
                    "symbol": frame.symbol,
                    "binary": frame.binary,
                    "samples": frame.samples,
                    "depth": frame.depth,
                    "is_kernel": frame.is_kernel,
                    "raw": frame.raw,
                    "children": [built[id(c)] for c in frame.children],
                }
                continue
            stack.append((frame, True))
            stack.extend((child, False) for child in frame.children)
        return built[id(root)]

    # ------------------------------------------------------------------
    # Frame identities for knowledge-store hydration
    # ------------------------------------------------------------------

    @staticmethod
    def frame_identities(
        thread: SpindumpThread, *, limit: int = 30
    ) -> List[Tuple[str, Optional[str], Optional[str]]]:
        """`(function_name, file_path, checksum)` triples for prior-knowledge lookup.

        Shaped for `format_prior_knowledge_for_functions`. File path and
        checksum are unknown at this point — always None.
        """
        return [(symbol, None, None) for symbol in SpindumpPromptBuilder.extract_symbol_hints(thread, limit=limit)]


__all__ = ["MAX_RENDER_DEPTH", "SpindumpPromptBuilder"]
