"""
Phase 6 check: `notification_unmatched`.

A notification is posted (`write`) with no observer (`read`), or observed with no
poster. Both are usually bugs: a dead post, or a handler that never fires.
"""

from typing import Any, Dict, List, Optional, Set

from .models import ACCESS_MUTATE, ACCESS_READ, ACCESS_WRITE, ITEM_NOTIFICATION
from .precheck_common import evidence, filtered_items, make_candidate

CHECK_NAME = "notification_unmatched"
_WRITE_KINDS = (ACCESS_WRITE, ACCESS_MUTATE)


def check_notification_unmatched(graph, item_ids: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    for item_id, item in filtered_items(graph, item_ids, ITEM_NOTIFICATION):
        posters = sorted(set(item.writers) | set(item.mutators))
        observers = sorted(item.readers)
        if posters and not observers:
            candidates.append(
                make_candidate(
                    CHECK_NAME,
                    item_id,
                    f"{item_id} is posted but has no observer",
                    [evidence(graph, item_id, p, _WRITE_KINDS, "poster") for p in posters],
                )
            )
        elif observers and not posters:
            candidates.append(
                make_candidate(
                    CHECK_NAME,
                    item_id,
                    f"{item_id} is observed but never posted",
                    [evidence(graph, item_id, o, (ACCESS_READ,), "observer") for o in observers],
                )
            )
    return candidates
