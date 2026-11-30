"""Orchestration layer — pipelines + session + event fan-out.

Public surface:

    AnalysisSession    — long-lived per-repo runtime handle (FastAPI-facing)
    AnalysisContext    — frozen typed config for one session
    AsyncResultSink    — write-through bridge to the sync publisher
    bounded_gather     — fault-isolated async fan-out with rate limiting
    WorkerOutcome      — typed result from bounded_gather
    Events:            RunStartedEvent, FunctionStartEvent,
                       FunctionCompleteEvent, FunctionFailedEvent,
                       RunCompletedEvent, RunFailedEvent
    Selectors:         select_functions, FunctionFilters, FunctionWorkItem
                       select_affected_functions, AffectedFunction
    Pipelines:         CodePipeline, DiffPipeline, TracePipeline,
                       PerfPipeline, SpindumpPipeline
"""

from __future__ import annotations

from .affected_selector import (
    AffectedFunction,
    AffectedFunctionSelection,
    select_affected_functions,
)
from .context import AnalysisContext
from .events import (
    AnalysisEvent,
    EventCallback,
    FunctionCompleteEvent,
    FunctionFailedEvent,
    FunctionStartEvent,
    RunCompletedEvent,
    RunFailedEvent,
    RunStartedEvent,
)
from .function_selector import (
    FunctionFilters,
    FunctionWorkItem,
    get_function_line_count,
    select_functions,
)
from .pipeline_code import CodePipeline, CodeRunSummary
from .pipeline_diff import (
    DiffCallTreeWork,
    DiffFunctionWork,
    DiffPipeline,
    DiffRunSummary,
)
from .pipeline_perf import (
    PerfPathWork,
    PerfPipeline,
    PerfRunSummary,
    perf_function_checksum,
)
from .pipeline_spindump import (
    DEFAULT_SPINDUMP_CATEGORY,
    SPINDUMP_CATEGORIES,
    SpindumpPipeline,
    SpindumpRunSummary,
    SpindumpWork,
    normalize_spindump_category,
)
from .pipeline_trace import (
    TracePipeline,
    TraceRunSummary,
    TraceWork,
)
from .result_sink import AsyncResultSink, PublishOutcome, ResultPublisher
from .session import AnalysisSession
from ..llm import WorkerOutcome, bounded_gather, summarize

__all__ = [
    "AffectedFunction",
    "AffectedFunctionSelection",
    "AnalysisContext",
    "AnalysisEvent",
    "AnalysisSession",
    "AsyncResultSink",
    "CodePipeline",
    "CodeRunSummary",
    "DiffCallTreeWork",
    "DiffFunctionWork",
    "DiffPipeline",
    "DiffRunSummary",
    "EventCallback",
    "FunctionCompleteEvent",
    "FunctionFailedEvent",
    "FunctionFilters",
    "FunctionStartEvent",
    "FunctionWorkItem",
    "PerfPathWork",
    "PerfPipeline",
    "PerfRunSummary",
    "PublishOutcome",
    "ResultPublisher",
    "RunCompletedEvent",
    "RunFailedEvent",
    "RunStartedEvent",
    "SPINDUMP_CATEGORIES",
    "DEFAULT_SPINDUMP_CATEGORY",
    "SpindumpPipeline",
    "SpindumpRunSummary",
    "SpindumpWork",
    "TracePipeline",
    "TraceRunSummary",
    "TraceWork",
    "WorkerOutcome",
    "bounded_gather",
    "normalize_spindump_category",
    "get_function_line_count",
    "perf_function_checksum",
    "select_affected_functions",
    "select_functions",
    "summarize",
]
