"""
Phase 6 check: `nil_mismatch`.

A writer can store `nil`/`NULL` in a data item (either its access was flagged
`FLAG_NIL_VALUE` by the Phase 2 extractor, or its Phase 4 contract says
`can_be_nil: true` for that item), and a reader force-unwraps or dereferences
the item without a nil check (`FLAG_FORCE_UNWRAP` and not `FLAG_NIL_CHECKED`).
"""

from typing import Any, Dict, List, Optional, Set

from .models import ACCESS_MUTATE, ACCESS_READ, ACCESS_WRITE, FLAG_FORCE_UNWRAP, FLAG_NIL_CHECKED, FLAG_NIL_VALUE
from .precheck_common import evidence, filtered_items, make_candidate

CHECK_NAME = "nil_mismatch"
_WRITE_KINDS = (ACCESS_WRITE, ACCESS_MUTATE)


def check_nil_mismatch(
    graph, contracts: Dict[str, Any], item_ids: Optional[Set[str]] = None
) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    for item_id, item in filtered_items(graph, item_ids):
        writers = sorted(set(item.writers) | set(item.mutators))
        nilable_writers = [w for w in writers if _can_write_nil(graph, contracts, item_id, w)]
        if not nilable_writers:
            continue
        for reader in sorted(item.readers):
            if not _force_unwraps_unchecked(graph, item_id, reader):
                continue
            for writer in nilable_writers:
                candidates.append(
                    make_candidate(
                        CHECK_NAME,
                        item_id,
                        f"{writer} can store nil in {item_id}; {reader} force-unwraps it without a nil check",
                        [
                            evidence(graph, item_id, writer, _WRITE_KINDS, "writer"),
                            evidence(graph, item_id, reader, (ACCESS_READ,), "reader"),
                        ],
                    )
                )
    return candidates


def _can_write_nil(graph, contracts: Dict[str, Any], item_id: str, writer: str) -> bool:
    has_nil_access = any(
        access.function == writer and access.kind in _WRITE_KINDS and FLAG_NIL_VALUE in access.flags
        for access in graph.accesses_to(item_id)
    )
    if has_nil_access:
        return True
    contract = contracts.get(writer) or {}
    return any(
        write.get("data_item") == item_id and write.get("can_be_nil") is True
        for write in contract.get("state_writes", [])
    )


def _force_unwraps_unchecked(graph, item_id: str, reader: str) -> bool:
    return any(
        access.function == reader
        and access.kind == ACCESS_READ
        and FLAG_FORCE_UNWRAP in access.flags
        and FLAG_NIL_CHECKED not in access.flags
        for access in graph.accesses_to(item_id)
    )
