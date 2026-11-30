#!/usr/bin/env python3
"""
Spindump Analysis Results Local File System Subscriber

Writes spindump analysis results to JSON files on the local filesystem, under
`{base_output_dir}/{repo_name}/results/spindump_analysis/`.

The trace publisher's shape (`add_trace_result(repo_name, trace_id, callstack,
result)`) already fits spindump results — one analysis unit, one callstack, one
result dict — so `TraceAnalysisResultsPublisher` is reused unchanged and only
the on-disk subscriber differs. This class inherits everything from the trace
subscriber, overriding just the results subdirectory and the filename scheme so
result files are keyed on `spindump_id` (`spindump_abm-helper_0xcb3`) rather
than a `trace_NNNN` index.

The runner publishes each result with `trace_id` set to the same `spindump_id`,
so the inherited `load_existing_results` re-hydrates the publisher's cache with
no override needed.
"""

from typing import Any, Dict

from .trace_analysys_results_local_fs_subscriber import (
    TraceAnalysysResultsLocalFSSubscriber,
)


class SpindumpAnalysysResultsLocalFSSubscriber(TraceAnalysysResultsLocalFSSubscriber):
    """Trace subscriber re-pointed at `results/spindump_analysis/`."""

    ANALYSIS_SUBDIR = "spindump_analysis"

    def _generate_filename(self, result: Dict[str, Any]) -> str:
        """Name the file after the `spindump_id` when one is present.

        Falls back to the trace subscriber's scheme (prompt file → trace_id →
        callstack hash) for any result written without one.
        """
        spindump_id = result.get("spindump_id", "")
        if spindump_id:
            safe = "".join(c for c in spindump_id if c.isalnum() or c in ("_", "-", "."))
            return f"{safe}_analysis.json"
        return super()._generate_filename(result)


__all__ = ["SpindumpAnalysysResultsLocalFSSubscriber"]
