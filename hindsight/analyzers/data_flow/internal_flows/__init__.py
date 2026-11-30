"""
Internal-flow analysis of the Data Flow Analyzer (`--check-data-flows`).

Finds logic bugs where pieces of code disagree about the same data: nil written
where a reader force-unwraps, milliseconds written where seconds are read,
encode/decode key mismatches, early returns that skip a persist, derived state
that is not recomputed. Plan: `docs/INTERNAL_FLOWS_PLAN.md`.

Import these modules lazily, only from `data_flow_analyzer.py`, so the other
analyzers never load them.

- `models`: data item identifiers and the shared records (StateAccess, DataItem, ...).
- `artifacts`: artifact file names and atomic JSON I/O.
- `pipeline`: runs the phases in order.

The LLM tool-conversation loop (`run_tool_conversation`) used by the phases
here lives in `..llm_conversation`, shared with the other data-flow analyzers
(`flow_vulnerability_analyzer.py`, `sink_analyzer.py`, `external_input_analyzer.py`);
the bounded worker pool lives in `..worker_pool`.
"""
