"""
Phase 6 checks on persisted keys: `persisted_key_unmatched` and `coding_key_mismatch`.

`persisted_key_unmatched` covers `defaults:`, `keychain:`, and `coredata:` items: a
key that is written but never read (or read but never written) back. `coding:` items
are handled separately by `coding_key_mismatch`, which compares the whole key set a
class encodes against the key set it decodes, rather than one key at a time.
"""

from typing import Any, Dict, List, Optional, Set

from .models import (
    ACCESS_MUTATE,
    ACCESS_READ,
    ACCESS_WRITE,
    ITEM_CODING,
    ITEM_COREDATA,
    ITEM_DEFAULTS,
    ITEM_KEYCHAIN,
    item_name_of,
)
from .precheck_common import evidence, filtered_items, make_candidate

PERSISTED_KEY_CHECK = "persisted_key_unmatched"
CODING_KEY_CHECK = "coding_key_mismatch"
_PERSISTED_KEY_ITEM_TYPES = (ITEM_DEFAULTS, ITEM_KEYCHAIN, ITEM_COREDATA)
_WRITE_KINDS = (ACCESS_WRITE, ACCESS_MUTATE)


def check_persisted_key_unmatched(graph, item_ids: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    for item_type in _PERSISTED_KEY_ITEM_TYPES:
        for item_id, item in filtered_items(graph, item_ids, item_type):
            writers = sorted(set(item.writers) | set(item.mutators))
            readers = sorted(item.readers)
            if writers and not readers:
                candidates.append(
                    make_candidate(
                        PERSISTED_KEY_CHECK,
                        item_id,
                        f"{item_id} is written but never read",
                        [evidence(graph, item_id, w, _WRITE_KINDS, "writer") for w in writers],
                    )
                )
            elif readers and not writers:
                candidates.append(
                    make_candidate(
                        PERSISTED_KEY_CHECK,
                        item_id,
                        f"{item_id} is read but never written",
                        [evidence(graph, item_id, r, (ACCESS_READ,), "reader") for r in readers],
                    )
                )
    return candidates


def check_coding_key_mismatch(graph, item_ids: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    by_class: Dict[str, List] = {}
    for item_id, item in filtered_items(graph, item_ids, ITEM_CODING):
        by_class.setdefault(item.owning_class, []).append((item_id, item))

    candidates: List[Dict[str, Any]] = []
    for owning_class in sorted(by_class):
        class_items = dict(by_class[owning_class])
        encoded_ids = {item_id for item_id, item in class_items.items() if item.writers or item.mutators}
        decoded_ids = {item_id for item_id, item in class_items.items() if item.readers}
        only_encoded = sorted(encoded_ids - decoded_ids)
        only_decoded = sorted(decoded_ids - encoded_ids)
        if not only_encoded and not only_decoded:
            continue

        evidence_list: List[Dict[str, Any]] = []
        for item_id in only_encoded:
            item = class_items[item_id]
            for writer in sorted(set(item.writers) | set(item.mutators)):
                evidence_list.append(evidence(graph, item_id, writer, _WRITE_KINDS, "encoder"))
        for item_id in only_decoded:
            item = class_items[item_id]
            for reader in sorted(item.readers):
                evidence_list.append(evidence(graph, item_id, reader, (ACCESS_READ,), "decoder"))

        keys = sorted(item_name_of(item_id).split(".", 1)[-1] for item_id in only_encoded + only_decoded)
        candidates.append(
            make_candidate(
                CODING_KEY_CHECK,
                f"coding:{owning_class}",
                f"{owning_class} encode/decode key sets differ: {', '.join(keys)}",
                evidence_list,
            )
        )
    return candidates
