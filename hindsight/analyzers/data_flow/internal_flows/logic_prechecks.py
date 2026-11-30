"""
Logic Prechecks - Phase 6 of `--check-data-flows`.

Six cheap, deterministic checks over the Phase 3 `DataFlowGraph` and Phase 4 function
contracts produce candidate issues with evidence. They never call the LLM; Phase 7
takes these candidates as hints and confirms (or refutes) them with the LLM. Each
check lives in its own module so this file stays a thin, readable entry point:

    precheck_nil.py            nil_mismatch
    precheck_keys.py           persisted_key_unmatched, coding_key_mismatch
    precheck_notifications.py  notification_unmatched
    precheck_pairs.py          pair_missing_partner
    precheck_units.py          units_mismatch
"""

from typing import Any, Dict, List, Optional, Set

from .precheck_keys import check_coding_key_mismatch, check_persisted_key_unmatched
from .precheck_nil import check_nil_mismatch
from .precheck_notifications import check_notification_unmatched
from .precheck_pairs import check_pair_missing_partner
from .precheck_units import check_units_mismatch


def run_prechecks(
    graph, contracts: Dict[str, Any], item_ids: Optional[Set[str]] = None
) -> List[Dict[str, Any]]:
    """
    Run all six Phase 6 checks and return their candidates in a deterministic order.

    `item_ids=None` checks every data item in `graph`; otherwise a check only looks at
    items in `item_ids` (a pair whose `data_items` do not intersect `item_ids` is
    skipped too).
    """
    candidates: List[Dict[str, Any]] = []
    candidates += check_nil_mismatch(graph, contracts, item_ids)
    candidates += check_persisted_key_unmatched(graph, item_ids)
    candidates += check_coding_key_mismatch(graph, item_ids)
    candidates += check_notification_unmatched(graph, item_ids)
    candidates += check_pair_missing_partner(graph, item_ids)
    candidates += check_units_mismatch(graph, contracts, item_ids)
    candidates.sort(key=lambda candidate: (candidate["check"], candidate["data_item"], candidate["summary"]))
    return candidates
