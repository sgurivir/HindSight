"""
paired_operations.py - Phase 3 pair detection: operations that must mirror each other.

Two ways a pair is found:

  - Same data item: encode/decode and save/load share one `coding:` /
    `defaults:`/`coredata:`/`keychain:` item, so its writers are the first
    half of the pair and its readers are the second half.
  - Same name pattern within a class: add*/remove*, register*/unregister*,
    start*/stop*, observe/remove-observer are paired by method-name prefix,
    grouped by the suffix after the prefix (`addObserver`/`removeObserver`
    pair on the empty suffix; `addItem:`/`removeItem:` pair on `item`).

A pair with no partner still appears, with the missing side as `[]`, so
Phase 6 can report it as `pair_missing_partner`.
"""

import re
from collections import defaultdict
from typing import Dict, List, Set, Tuple

from .models import (
    ITEM_CODING,
    ITEM_COREDATA,
    ITEM_DEFAULTS,
    ITEM_KEYCHAIN,
    PAIR_ADD_REMOVE,
    PAIR_ENCODE_DECODE,
    PAIR_OBSERVE_UNOBSERVE,
    PAIR_REGISTER_UNREGISTER,
    PAIR_SAVE_LOAD,
    PAIR_START_STOP,
    DataItem,
    PairedOperation,
    owning_class_of,
)

_PERSISTED_PAIR_ITEM_TYPES = (ITEM_DEFAULTS, ITEM_COREDATA, ITEM_KEYCHAIN)

# (pair kind, prefixes for the first half, prefixes for the second half)
_NAME_PAIR_PATTERNS: Tuple[Tuple[str, Tuple[str, ...], Tuple[str, ...]], ...] = (
    (PAIR_ADD_REMOVE, ("add",), ("remove",)),
    (PAIR_REGISTER_UNREGISTER, ("register",), ("unregister", "deregister")),
    (PAIR_START_STOP, ("start", "begin"), ("stop", "end")),
    (PAIR_OBSERVE_UNOBSERVE, ("addobserver", "observe"), ("removeobserver", "stopobserving", "unobserve")),
)


def detect_paired_operations(items: Dict[str, DataItem]) -> List[PairedOperation]:
    """All paired operations found across every data item."""
    pairs = _item_based_pairs(items)
    pairs.extend(_name_based_pairs(items))
    return pairs


def _item_based_pairs(items: Dict[str, DataItem]) -> List[PairedOperation]:
    pairs: List[PairedOperation] = []
    for item_id, item in items.items():
        if item.item_type == ITEM_CODING:
            kind = PAIR_ENCODE_DECODE
        elif item.item_type in _PERSISTED_PAIR_ITEM_TYPES:
            kind = PAIR_SAVE_LOAD
        else:
            continue
        if not item.writers and not item.readers:
            continue
        pairs.append(PairedOperation(
            kind=kind, owning_class=item.owning_class,
            first=sorted(item.writers), second=sorted(item.readers), data_items=[item_id],
        ))
    return pairs


def _name_based_pairs(items: Dict[str, DataItem]) -> List[PairedOperation]:
    """Pair functions by name prefix within the same class, among functions that touch a data item."""
    functions_by_class: Dict[str, Set[str]] = defaultdict(set)
    items_by_function: Dict[str, Set[str]] = defaultdict(set)
    for item_id, item in items.items():
        for function in item.writers + item.readers + item.mutators:
            functions_by_class[owning_class_of(function)].add(function)
            items_by_function[function].add(item_id)

    pairs: List[PairedOperation] = []
    for owning_class, functions in functions_by_class.items():
        for kind, first_prefixes, second_prefixes in _NAME_PAIR_PATTERNS:
            firsts = _group_by_suffix(functions, first_prefixes)
            seconds = _group_by_suffix(functions, second_prefixes)
            for suffix in sorted(set(firsts) | set(seconds)):
                first_funcs = sorted(firsts.get(suffix, []))
                second_funcs = sorted(seconds.get(suffix, []))
                touched: Set[str] = set()
                for function in first_funcs + second_funcs:
                    touched |= items_by_function[function]
                pairs.append(PairedOperation(
                    kind=kind, owning_class=owning_class,
                    first=first_funcs, second=second_funcs, data_items=sorted(touched),
                ))
    return pairs


def _group_by_suffix(functions: Set[str], prefixes: Tuple[str, ...]) -> Dict[str, List[str]]:
    """`addItem:` with prefix `add` -> suffix `item`; `addObserver:` with prefix `add` -> suffix `observer`."""
    groups: Dict[str, List[str]] = defaultdict(list)
    for function in functions:
        method = function.rsplit("::", 1)[-1]
        lowered = method.lower()
        for prefix in prefixes:
            if lowered.startswith(prefix):
                suffix = re.split(r"[:(]", method[len(prefix):], maxsplit=1)[0].lower()
                groups[suffix].append(function)
                break
    return groups
