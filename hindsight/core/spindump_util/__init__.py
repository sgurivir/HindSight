"""Spindump parsing + preparation utilities.

Pure, dependency-free helpers that turn a macOS/iOS spindump text file into
per-thread LLM work units:

    parse_spindump          — text → `SpindumpReport` (processes → threads → frame tree)
    filter_idle_threads     — cheap non-LLM pre-pass that drops parked threads
    FrameFileResolver       — deterministic frame → repo-file narrowing (no LLM)
    SpindumpPromptBuilder   — renders a thread's frame tree into a prompt

Nothing in this package calls an LLM or touches the network.
"""

from .frame_file_resolver import (
    FrameFileResolver,
    FrameResolution,
    SYSTEM_BINARY_PREFIXES,
    extract_identifiers,
    is_system_binary,
)
from .idle_filter import (
    EVENT_WAIT_FRAMES,
    IdleFilterStats,
    PARKED_LEAF_SYMBOLS,
    filter_idle_threads,
    is_idle_thread,
)
from .spindump_parser import (
    SpindumpFrame,
    SpindumpProcess,
    SpindumpReport,
    SpindumpThread,
    parse_spindump,
    parse_spindump_text,
)
from .spindump_prompt_builder import SpindumpPromptBuilder

__all__ = [
    "EVENT_WAIT_FRAMES",
    "FrameFileResolver",
    "FrameResolution",
    "IdleFilterStats",
    "PARKED_LEAF_SYMBOLS",
    "SYSTEM_BINARY_PREFIXES",
    "SpindumpFrame",
    "SpindumpProcess",
    "SpindumpPromptBuilder",
    "SpindumpReport",
    "SpindumpThread",
    "extract_identifiers",
    "filter_idle_threads",
    "is_idle_thread",
    "is_system_binary",
    "parse_spindump",
    "parse_spindump_text",
]
