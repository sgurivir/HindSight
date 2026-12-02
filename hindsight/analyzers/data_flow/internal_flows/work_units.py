"""
Work units for Phase 7 LLM logic checks: pair, data-item consistency, and hop checks.

`build_work_units` scopes the LLM logic-check pass to the prioritized data items
(Phase 5), with the Phase 4 contracts of the functions involved and the Phase 6
pre-check candidates attached as unconfirmed hints. The list is capped at
`max_units`, with a share of the cap reserved for hop checks so pair and
data-item checks cannot crowd them out; the units that do not fit are kept as
`WorkUnitPlan.skipped` so the run can report what it did not check.
"""

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional

from ....core.constants import INTERNAL_FLOW_HOP_UNIT_SHARE

UNIT_PAIR = "pair"
UNIT_DATA_ITEM = "data_item"
UNIT_HOP = "hop"
UNIT_TYPES = (UNIT_PAIR, UNIT_DATA_ITEM, UNIT_HOP)


@dataclass
class WorkUnit:
    """One thing for the LLM to check: a pair, a data item, or a hop between two functions."""

    unit_type: str  # One of UNIT_TYPES
    key: str
    data_items: List[str]
    functions: List[str]
    contracts: Dict[str, dict]  # Contracts of `functions` that exist, keyed by function
    contract_hash: str  # Hash of `contracts`; part of the cache key
    hints: List[dict]  # Phase 6 candidates, unconfirmed
    pair: Optional[dict] = None  # PairedOperation.to_dict() for pair units
    priority: float = 0.0


@dataclass
class WorkUnitPlan:
    """The units selected within the budget, and the ones left out because of it."""

    units: List[WorkUnit]
    skipped: List[WorkUnit] = field(default_factory=list)

    def skipped_by_type(self) -> Dict[str, int]:
        return dict(Counter(unit.unit_type for unit in self.skipped))

    def skipped_to_dicts(self) -> List[Dict[str, Any]]:
        """The skipped units without contracts or hints, for the skipped-units artifact."""
        return units_to_dicts(self.skipped)


def units_to_dicts(units: List[WorkUnit]) -> List[Dict[str, Any]]:
    """The units without contracts or hints, as written to the skipped-units artifact."""
    return [
        {
            "key": unit.key,
            "unit_type": unit.unit_type,
            "priority": unit.priority,
            "data_items": unit.data_items,
            "functions": unit.functions,
        }
        for unit in units
    ]


def contract_hash_of(contracts: Dict[str, Dict[str, Any]]) -> str:
    """Stable sha256 of the sorted-JSON contracts, so an edited contract changes the key."""
    payload = json.dumps(contracts, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def with_context(
    unit: WorkUnit, contracts: Dict[str, Dict[str, Any]], candidates: List[Dict[str, Any]]
) -> WorkUnit:
    """
    A copy of `unit` with the contracts of its functions and the Phase 6 hints
    of its data items, as the builders below attach them. Lets a unit planned
    before its contracts existed be checked once they do.
    """
    unit_contracts = _contracts_for(contracts, unit.functions)
    return replace(
        unit,
        contracts=unit_contracts,
        contract_hash=contract_hash_of(unit_contracts),
        hints=[h for data_item in unit.data_items for h in _hints_for_item(candidates, data_item)],
    )


def build_work_units(
    graph: Any,
    prioritized: List[Dict[str, Any]],
    contracts: Dict[str, Dict[str, Any]],
    candidates: List[Dict[str, Any]],
    max_units: Optional[int],
    hop_share: float = INTERNAL_FLOW_HOP_UNIT_SHARE,
) -> List[WorkUnit]:
    """The units `plan_work_units` selects within `max_units`."""
    return plan_work_units(graph, prioritized, contracts, candidates, max_units, hop_share).units


def plan_work_units(
    graph: Any,
    prioritized: List[Dict[str, Any]],
    contracts: Dict[str, Dict[str, Any]],
    candidates: List[Dict[str, Any]],
    max_units: int,
    hop_share: float = INTERNAL_FLOW_HOP_UNIT_SHARE,
) -> WorkUnitPlan:
    """
    Build the pair, data-item and hop units for the prioritized data items and
    select at most `max_units` of them.

    Up to `hop_share` of the budget (rounded up) is reserved for hop units
    (call edges or write-then-read edges between the functions that touch a
    prioritized item); pair and data-item units fill the rest, and whichever
    kind has fewer units than its share gives the remainder to the other.
    Within each kind, the highest-priority units are kept. The selected units
    are ordered by priority (descending), pair and data-item units first on a
    tie, so a `max_new_flows` cap on the list also reaches hop units.
    """
    ordered_items = sorted(prioritized, key=lambda item: item.get("score", 0.0), reverse=True)
    item_scores = {item["item_id"]: item.get("score", 0.0) for item in ordered_items}

    primary_units = _build_pair_units(graph, ordered_items, item_scores, contracts, candidates)
    primary_units += _build_data_item_units(graph, ordered_items, contracts, candidates)
    primary_units.sort(key=lambda unit: unit.priority, reverse=True)

    hop_units = _build_hop_units(graph, ordered_items, item_scores, contracts, candidates)
    hop_units.sort(key=lambda unit: unit.priority, reverse=True)

    budget = len(primary_units) + len(hop_units) if max_units is None else max(0, max_units)
    hop_reserve = min(len(hop_units), math.ceil(budget * hop_share))
    primary_count = min(len(primary_units), budget - hop_reserve)
    hop_count = min(len(hop_units), budget - primary_count)

    # `sorted` is stable, so on equal priority the primary units stay ahead of the hops.
    selected = sorted(
        primary_units[:primary_count] + hop_units[:hop_count], key=lambda unit: unit.priority, reverse=True
    )
    return WorkUnitPlan(units=selected, skipped=primary_units[primary_count:] + hop_units[hop_count:])


def _contracts_for(all_contracts: Dict[str, Dict[str, Any]], functions: List[str]) -> Dict[str, Dict[str, Any]]:
    return {f: all_contracts[f] for f in functions if f in all_contracts}


def _hints_for_item(candidates: List[Dict[str, Any]], item_id: str) -> List[Dict[str, Any]]:
    return [dict(c, unconfirmed=True) for c in candidates if c.get("data_item") == item_id]


def _build_pair_units(
    graph: Any,
    ordered_items: List[Dict[str, Any]],
    item_scores: Dict[str, float],
    contracts: Dict[str, Dict[str, Any]],
    candidates: List[Dict[str, Any]],
) -> List[WorkUnit]:
    """
    One unit per distinct paired operation touching a prioritized item.

    `ordered_items` is sorted by score descending, so the first item that
    reaches a given pair sets that pair's priority.
    """
    units: List[WorkUnit] = []
    seen_keys = set()
    for item in ordered_items:
        for pair in graph.pairs_for_item(item["item_id"]):
            pair_dict = pair.to_dict() if hasattr(pair, "to_dict") else dict(pair)
            key = f"pair:{pair_dict['key']}"
            if key in seen_keys:
                continue
            seen_keys.add(key)

            functions = sorted(set(pair_dict.get("first", [])) | set(pair_dict.get("second", [])))
            data_items = [i for i in pair_dict.get("data_items", []) if i in item_scores] or [item["item_id"]]
            hints = [h for data_item in data_items for h in _hints_for_item(candidates, data_item)]
            unit_contracts = _contracts_for(contracts, functions)

            units.append(WorkUnit(
                unit_type=UNIT_PAIR,
                key=key,
                data_items=data_items,
                functions=functions,
                contracts=unit_contracts,
                contract_hash=contract_hash_of(unit_contracts),
                hints=hints,
                pair=pair_dict,
                priority=item.get("score", 0.0),
            ))
    return units


def _build_data_item_units(
    graph: Any,
    ordered_items: List[Dict[str, Any]],
    contracts: Dict[str, Dict[str, Any]],
    candidates: List[Dict[str, Any]],
) -> List[WorkUnit]:
    """One unit per prioritized data item, with all its writers', readers' and mutators' contracts."""
    units: List[WorkUnit] = []
    for item in ordered_items:
        item_id = item["item_id"]
        functions = sorted(
            set(graph.writers_of(item_id)) | set(graph.readers_of(item_id)) | set(graph.mutators_of(item_id))
        )
        unit_contracts = _contracts_for(contracts, functions)
        units.append(WorkUnit(
            unit_type=UNIT_DATA_ITEM,
            key=f"data_item:{item_id}",
            data_items=[item_id],
            functions=functions,
            contracts=unit_contracts,
            contract_hash=contract_hash_of(unit_contracts),
            hints=_hints_for_item(candidates, item_id),
            priority=item.get("score", 0.0),
        ))
    return units


def _build_hop_units(
    graph: Any,
    ordered_items: List[Dict[str, Any]],
    item_scores: Dict[str, float],
    contracts: Dict[str, Dict[str, Any]],
    candidates: List[Dict[str, Any]],
) -> List[WorkUnit]:
    """
    One unit per call edge or write-then-read edge between two functions that
    touch a prioritized data item.
    """
    prioritized_functions = set()
    for item in ordered_items:
        item_id = item["item_id"]
        prioritized_functions |= set(graph.writers_of(item_id))
        prioritized_functions |= set(graph.readers_of(item_id))
        prioritized_functions |= set(graph.mutators_of(item_id))

    units: List[WorkUnit] = []
    seen_keys = set()

    for function in sorted(prioritized_functions):
        for callee in graph.callees_of(function):
            if callee == function or callee not in prioritized_functions:
                continue
            key = f"hop:call:{function}->{callee}"
            if key in seen_keys:
                continue
            seen_keys.add(key)

            touched = sorted(set(graph.items_touched_by(function)) | set(graph.items_touched_by(callee)))
            priority = max((item_scores.get(i, 0.0) for i in touched), default=0.0)
            functions = [function, callee]
            unit_contracts = _contracts_for(contracts, functions)
            hints = [h for data_item in touched for h in _hints_for_item(candidates, data_item)]

            units.append(WorkUnit(
                unit_type=UNIT_HOP,
                key=key,
                data_items=touched,
                functions=functions,
                contracts=unit_contracts,
                contract_hash=contract_hash_of(unit_contracts),
                hints=hints,
                priority=priority,
            ))

    for item in ordered_items:
        item_id = item["item_id"]
        for writer in graph.writers_of(item_id):
            for reader in graph.readers_of(item_id):
                if writer == reader:
                    continue
                key = f"hop:write_read:{item_id}:{writer}->{reader}"
                if key in seen_keys or not graph.paths_between(writer, reader):
                    continue
                seen_keys.add(key)

                functions = [writer, reader]
                unit_contracts = _contracts_for(contracts, functions)
                units.append(WorkUnit(
                    unit_type=UNIT_HOP,
                    key=key,
                    data_items=[item_id],
                    functions=functions,
                    contracts=unit_contracts,
                    contract_hash=contract_hash_of(unit_contracts),
                    hints=_hints_for_item(candidates, item_id),
                    priority=item.get("score", 0.0),
                ))
    return units
