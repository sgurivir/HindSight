"""
Shared helpers for the Phase 6 deterministic pre-check modules.

Every check module (`precheck_nil.py`, `precheck_keys.py`, `precheck_notifications.py`,
`precheck_pairs.py`, `precheck_units.py`) builds its candidates out of these small
helpers, so the `evidence` shape and the `item_ids` filter behave the same way in all
six checks. `logic_prechecks.py` only orchestrates; it does not define any of this,
to avoid a dependency cycle between it and the check modules.
"""

from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from .models import StateAccess


def filtered_items(graph, item_ids: Optional[Set[str]], item_type: Optional[str] = None) -> Iterator[Tuple[str, Any]]:
    """Yield `(item_id, item)` pairs from `graph.items`, in id order, honoring the filters."""
    for item_id, item in sorted(graph.items.items()):
        if item_ids is not None and item_id not in item_ids:
            continue
        if item_type is not None and item.item_type != item_type:
            continue
        yield item_id, item


def access_for(graph, item_id: str, function: str, kinds: Iterable[str]) -> Optional[StateAccess]:
    """The earliest access by `function` to `item_id` whose kind is in `kinds`, or None."""
    kind_set = set(kinds)
    matches = [
        access
        for access in graph.accesses_to(item_id)
        if access.function == function and access.kind in kind_set
    ]
    if not matches:
        return None
    return min(matches, key=lambda access: (access.line, access.snippet))


def evidence(graph, item_id: str, function: str, kinds: Iterable[str], role: str) -> Dict[str, Any]:
    """
    One `evidence` entry: `function`'s recorded access to `item_id`, with `role` attached.

    Falls back to a location-less entry when no matching access is recorded (e.g. a fake
    test graph, or a function known only from a contract), so a check never crashes for
    lack of evidence.
    """
    access = access_for(graph, item_id, function, kinds)
    if access is None:
        return {"function": function, "file": "", "line": 0, "snippet": "", "role": role}
    return {
        "function": function,
        "file": access.file,
        "line": access.line,
        "snippet": access.snippet,
        "role": role,
    }


def make_candidate(check: str, data_item: str, summary: str, evidence_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"check": check, "data_item": data_item, "summary": summary, "evidence": evidence_list}
