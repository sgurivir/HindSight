"""
Phase 6 check: `pair_missing_partner`.

A `PairedOperation` (encode/decode, save/load, add/remove, register/unregister,
start/stop, observe/unobserve) whose `second` group is empty: the first half exists
with no matching partner in the same class.
"""

from typing import Any, Dict, List, Optional, Set

from .models import ACCESS_MUTATE, ACCESS_READ, ACCESS_WRITE
from .precheck_common import evidence, make_candidate

CHECK_NAME = "pair_missing_partner"
_FIRST_SIDE_KINDS = (ACCESS_WRITE, ACCESS_MUTATE, ACCESS_READ)


def check_pair_missing_partner(graph, item_ids: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    for pair in sorted(graph.pairs, key=lambda p: p.key):
        if pair.second:
            continue
        if item_ids is not None and not (set(pair.data_items) & item_ids):
            continue
        data_item = pair.data_items[0] if pair.data_items else ""
        first = sorted(pair.first)
        candidates.append(
            make_candidate(
                CHECK_NAME,
                data_item,
                f"{pair.kind} pair for {pair.owning_class} has no partner for {', '.join(first)}",
                [evidence(graph, data_item, function, _FIRST_SIDE_KINDS, "first") for function in first],
            )
        )
    return candidates
