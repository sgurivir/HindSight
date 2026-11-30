"""
state_access.py - Phase 2: extract every property, key and notification access.

Orchestrates the per-language extractors (`objc_access_extractor.py`,
`swift_access_extractor.py`) over every function in the merged call graph,
building a `StateAccessIndex`: every `StateAccess` found, plus `FunctionFacts`
for every included function (used by later phases to score, cache and
prompt). Languages without a dedicated extractor (plan decision D2) still get
`FunctionFacts` but no accesses; Phase 4 contracts cover them instead.
"""

import hashlib
import os
from typing import Any, Callable, Dict, List, Optional, Set

from . import function_traits, objc_access_extractor, swift_access_extractor
from .key_constants import resolve_key_constants
from .models import LANG_C, LANG_OBJC, LANG_SWIFT, FunctionFacts, StateAccess, StateAccessIndex, owning_class_of

# `(function_name, file_path) -> bool`: True if the function passes the directory/file filters.
FunctionFilter = Callable[[str, str], bool]


def extract_state_accesses(
    call_graph_data: List[Dict[str, Any]], repo_path: str, include_function: FunctionFilter
) -> StateAccessIndex:
    """Build the state-access index for every included function in the merged call graph."""
    index = StateAccessIndex()
    key_constants = resolve_key_constants(call_graph_data, repo_path)
    line_cache: Dict[str, Optional[List[str]]] = {}
    property_cache: Dict[str, Set[str]] = {}

    for file_entry in call_graph_data if isinstance(call_graph_data, list) else []:
        file_path = file_entry.get("file", "")
        if not file_path:
            continue
        language = function_traits.detect_language(file_path)

        for func_entry in file_entry.get("functions", []):
            function = func_entry.get("function", "")
            context = func_entry.get("context", {}) or {}
            start, end = context.get("start"), context.get("end")
            if not function or not isinstance(start, int) or not isinstance(end, int):
                continue
            if not include_function(function, file_path):
                continue

            lines = _read_lines(repo_path, file_path, line_cache)
            if lines is None:
                continue
            body = "".join(lines[max(start - 1, 0):end])
            owning_class = owning_class_of(function)

            index.accesses.extend(
                _extract_accesses(
                    language, function, owning_class, file_path, start, body, key_constants,
                    lambda: _declared_properties(repo_path, file_path, property_cache),
                )
            )
            index.functions[function] = FunctionFacts(
                function=function,
                owning_class=owning_class,
                file=file_path,
                start_line=start,
                end_line=end,
                language=language,
                body_hash=hashlib.sha256(body.encode("utf-8")).hexdigest(),
                is_initializer=function_traits.is_initializer(function, language),
                dispatches_async=function_traits.dispatches_async(body, language),
                is_ui=function_traits.is_ui(body, language),
            )

    return index


def summarize_accesses(index: StateAccessIndex) -> Dict[str, Dict[str, int]]:
    """Counts of accesses by kind (read/write/mutate) and by item type (prop/defaults/...)."""
    by_kind: Dict[str, int] = {}
    by_item_type: Dict[str, int] = {}
    for access in index.accesses:
        by_kind[access.kind] = by_kind.get(access.kind, 0) + 1
        item_type = access.data_item.split(":", 1)[0]
        by_item_type[item_type] = by_item_type.get(item_type, 0) + 1
    return {"by_kind": by_kind, "by_item_type": by_item_type}


def _extract_accesses(
    language: str,
    function: str,
    owning_class: str,
    file_path: str,
    start: int,
    body: str,
    key_constants: Dict[str, str],
    declared_properties: Callable[[], Set[str]],
) -> List[StateAccess]:
    if language in (LANG_OBJC, LANG_C):
        return objc_access_extractor.extract(function, owning_class, file_path, start, body, key_constants)
    if language == LANG_SWIFT:
        return swift_access_extractor.extract(
            function, owning_class, file_path, start, body, key_constants, declared_properties()
        )
    return []  # No dedicated extractor (plan decision D2); Phase 4 contracts cover these functions.


def _declared_properties(repo_path: str, file_path: str, cache: Dict[str, Set[str]]) -> Set[str]:
    """Swift property names declared anywhere in the file, computed once per file and cached."""
    if file_path not in cache:
        text = _read_whole_file(repo_path, file_path)
        cache[file_path] = swift_access_extractor.collect_declared_properties(text) if text else set()
    return cache[file_path]


def _read_lines(repo_path: str, file_path: str, cache: Dict[str, Optional[List[str]]]) -> Optional[List[str]]:
    if file_path not in cache:
        path = file_path if os.path.isabs(file_path) else os.path.join(repo_path, file_path)
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                cache[file_path] = f.readlines()
        except OSError:
            cache[file_path] = None
    return cache[file_path]


def _read_whole_file(repo_path: str, file_path: str) -> Optional[str]:
    path = file_path if os.path.isabs(file_path) else os.path.join(repo_path, file_path)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None
