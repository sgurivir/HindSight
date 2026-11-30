"""
Flow Prioritizer - chooses which candidate flows Step 7 analyzes.

Path discovery can emit thousands of candidate flows, but Step 7 analyzes at
most `flow_vuln_max_flows`. Flows are ordered by how severe their sink category
is, then by path length (shorter paths are more likely to be exploitable). The
flows that do not fit are counted per sink category so the caller can report
what was skipped.
"""

from collections import Counter
from typing import Any, Dict, List, Tuple

# Lower rank = analyzed first. Categories not listed here rank last.
SINK_CATEGORY_RANK: Dict[str, int] = {
    # Memory corruption, code execution and privilege changes.
    "memory_operation": 0,
    "process_execution": 0,
    "deserialization": 0,
    "privilege_boundary": 0,
    "query_construction": 0,
    "dynamic_dispatch": 0,
    # Persistent or cross-boundary state changes.
    "file_system_write": 1,
    "ipc_output": 1,
    "url_path_construction": 1,
    "system_state_modification": 1,
    "database_write": 1,
    "cryptographic_operation": 1,
    "markup_generation": 1,
    # Output, logging and resource use.
    "network_output": 2,
    "logging_with_user_data": 2,
    "resource_allocation": 2,
    "notification_broadcast": 2,
}
_UNKNOWN_CATEGORY_RANK = 3


def prioritize_flows(
    flows: List[Dict[str, Any]], max_flows: int
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """
    Order flows by sink-category severity, then path length, and keep the first `max_flows`.

    Returns:
        (selected flows, number of skipped flows per sink category)
    """
    ordered = sorted(flows, key=_priority_key)
    selected = ordered[:max_flows]
    skipped = Counter(flow.get("sink_category", "unknown") for flow in ordered[max_flows:])
    return selected, dict(sorted(skipped.items(), key=lambda item: -item[1]))


def _priority_key(flow: Dict[str, Any]) -> Tuple[int, int]:
    rank = SINK_CATEGORY_RANK.get(flow.get("sink_category", ""), _UNKNOWN_CATEGORY_RANK)
    return rank, flow.get("path_length", 99)
