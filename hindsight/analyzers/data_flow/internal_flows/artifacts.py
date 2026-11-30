"""
File names and JSON I/O for the internal-flow artifacts in `data_flow_analysis/`.

Writes are atomic (temporary file, then `os.replace`), so a canceled run never
leaves a half-written artifact or cache behind.
"""

import asyncio
import json
import os
import tempfile
from typing import Any, Dict, List, Optional

STATE_ACCESSES_FILE = "state_accesses.json"
DATA_ITEMS_FILE = "data_items.json"
DATA_FLOW_GRAPH_FILE = "data_flow_graph.json"
FUNCTION_CONTRACTS_FILE = "function_contracts.json"
CONTRACT_CACHE_FILE = "contract_cache.json"
PRIORITIZED_DATA_ITEMS_FILE = "prioritized_data_items.json"
LOGIC_PRECHECK_CANDIDATES_FILE = "logic_precheck_candidates.json"
LOGIC_CHECK_CACHE_FILE = "logic_check_cache.json"
LOGIC_CHECK_SKIPPED_UNITS_FILE = "logic_check_skipped_units.json"
VERIFICATION_CACHE_FILE = "logic_verification_cache.json"
INTERNAL_FLOW_ISSUES_FILE = "internal_flow_issues.json"
FILTERED_FINDINGS_FILE = "internal_flow_filtered_findings.json"
PROMPTS_SUBDIR = os.path.join("prompts_sent", "internal_flows")


def write_json_atomic(path: str, data: Any) -> None:
    """Write `data` as indented JSON to `path`, replacing any existing file atomically."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def read_json(path: str, default: Any = None) -> Any:
    """Return the parsed JSON at `path`, or `default` if the file is missing or invalid."""
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


class JsonCache:
    """
    A string-keyed JSON cache file shared by the async workers of one phase.

    `put` persists the whole cache after each entry (atomically, off the event
    loop), so finished work survives a crash or cancellation.
    """

    def __init__(self, path: Optional[str]):
        self._path = path
        self._entries: Dict[str, Any] = {}
        self._lock = asyncio.Lock()
        if path:
            loaded = read_json(path, {})
            if isinstance(loaded, dict):
                self._entries = loaded

    def __contains__(self, key: str) -> bool:
        return key in self._entries

    def __len__(self) -> int:
        return len(self._entries)

    def keys(self) -> List[str]:
        return list(self._entries)

    def get(self, key: str, default: Any = None) -> Any:
        return self._entries.get(key, default)

    async def put(self, key: str, value: Any) -> None:
        async with self._lock:
            self._entries[key] = value
            if self._path:
                snapshot = dict(self._entries)
                await asyncio.to_thread(write_json_atomic, self._path, snapshot)
