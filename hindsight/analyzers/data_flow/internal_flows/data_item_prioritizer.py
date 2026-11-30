"""
Data Item Prioritizer - Phase 5 of `--check-data-flows`.

Scores every data item in the Phase 3 `DataFlowGraph` and keeps the highest-scoring
`max_items`, same shape as `flow_prioritizer.prioritize_flows`. Phase 4 (contracts)
and Phases 6-7 (checks) then spend their LLM and time budget on the items most
likely to carry a logic bug, instead of every item the repository touches.

Scoring only looks at the item's shape in the graph (how many writers, whether it
outlives the process, ...), never at its name or content.
"""

from collections import Counter
from fnmatch import fnmatch
from typing import Any, Dict, List, Optional, Tuple

from .models import PERSISTED_ITEM_TYPES, owning_class_of

# Phase 5 scoring weights. Kept together so the trade-offs are visible at a glance;
# tune the numbers here, not inside `_score_item`.
_WEIGHTS: Dict[str, float] = {
    "persisted": 3.0,  # defaults / coding / coredata / keychain items outlive the process
    "multiple_writers": 2.0,  # more than one function writes it: writers can disagree
    "writers_multiple_classes": 2.0,  # writers span more than one class: harder to keep in sync
    "cross_function": 1.0,  # written and read in different functions: a contract, not a local detail
    "dispatches_async": 1.5,  # touched by code that hops queues/actors: ordering/threading bugs
    "read_by_ui": 1.5,  # a UI reader turns a data bug into a visible one
    "paired": 1.5,  # part of a detected pair (encode/decode, add/remove, ...)
    "initializer_only_write": -2.0,  # written once at init, read later: unlikely to drift
    "single_function_private": -3.0,  # one function writes and reads it: nothing else can disagree
}


def prioritize_data_items(
    graph, max_items: int, include_patterns: List[str]
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """
    Score and rank every item in `graph.items`, then keep the top `max_items`.

    `include_patterns` are `fnmatch` globs matched against item ids (e.g.
    `"defaults:*"`). A matching item is always selected, even if its score would
    put it outside `max_items`: it is added on top of the cap rather than taking a
    slot from another item, and it does not count against the cap either, so a
    handful of config-pinned items cannot crowd out the highest-scoring ones.

    Returns `(selected, skipped_by_type)`: `selected` is ordered by score descending,
    then item id ascending (deterministic tie-break); `skipped_by_type` counts, per
    item type, the items that did not make the cut.
    """
    scored = [_score_item(item, graph) for item in graph.items.values()]
    ordered = sorted(scored, key=lambda entry: (-entry["score"], entry["item_id"]))

    top = ordered[: max(max_items, 0)]
    top_ids = {entry["item_id"] for entry in top}
    forced = [
        entry
        for entry in ordered
        if entry["item_id"] not in top_ids and _matches_any(entry["item_id"], include_patterns)
    ]
    for entry in forced:
        entry["reasons"] = entry["reasons"] + ["matches an internal_flow_include_items pattern"]

    selected = sorted(top + forced, key=lambda entry: (-entry["score"], entry["item_id"]))
    selected_ids = {entry["item_id"] for entry in selected}
    skipped = Counter(entry["item_type"] for entry in ordered if entry["item_id"] not in selected_ids)
    return selected, dict(sorted(skipped.items(), key=lambda pair: -pair[1]))


def _matches_any(item_id: str, patterns: List[str]) -> bool:
    return any(fnmatch(item_id, pattern) for pattern in patterns)


def _score_item(item, graph) -> Dict[str, Any]:
    score = 0.0
    reasons: List[str] = []

    def apply(weight_key: str, reason: str) -> None:
        nonlocal score
        score += _WEIGHTS[weight_key]
        reasons.append(reason)

    writers = sorted(set(item.writers) | set(item.mutators))
    readers = sorted(item.readers)
    same_single_function = len(writers) == 1 and len(readers) == 1 and writers[0] == readers[0]

    if item.item_type in PERSISTED_ITEM_TYPES:
        apply("persisted", f"persisted item ({item.item_type})")

    if len(writers) > 1:
        apply("multiple_writers", f"{len(writers)} writers")

    writer_classes = {owning_class_of(function) for function in writers if owning_class_of(function)}
    if len(writer_classes) > 1:
        apply("writers_multiple_classes", f"writers span {len(writer_classes)} classes")

    if writers and readers and not same_single_function:
        apply("cross_function", "written and read in different functions")

    touching = set(writers) | set(readers)
    if any(_dispatches_async(graph, function) for function in touching):
        apply("dispatches_async", "touched by a function that dispatches to another queue/actor")

    if any(_is_ui(graph, function) for function in readers):
        apply("read_by_ui", "read by UI code")

    pairs = graph.pairs_for_item(item.item_id)
    if pairs:
        kinds = sorted({pair.kind for pair in pairs})
        apply("paired", f"part of a pair ({', '.join(kinds)})")

    if len(writers) == 1 and readers and not same_single_function and _is_initializer(graph, writers[0]):
        apply("initializer_only_write", "written once in an initializer, read elsewhere")

    if same_single_function and not pairs:
        apply("single_function_private", "single writer and reader in the same function")

    data = item.to_dict()
    data["score"] = score
    data["reasons"] = reasons
    return data


def _facts(graph, function: str) -> Optional[Any]:
    return graph.functions.get(function)


def _dispatches_async(graph, function: str) -> bool:
    facts = _facts(graph, function)
    return bool(facts and facts.dispatches_async)


def _is_ui(graph, function: str) -> bool:
    facts = _facts(graph, function)
    return bool(facts and facts.is_ui)


def _is_initializer(graph, function: str) -> bool:
    facts = _facts(graph, function)
    return bool(facts and facts.is_initializer)
