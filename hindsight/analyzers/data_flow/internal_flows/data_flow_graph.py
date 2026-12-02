"""
data_flow_graph.py - Phase 3: the data-flow graph over calls and state accesses.

Combines the call graph (plus `add_selector_edges` and `add_protocol_edges`)
with the Phase 2 state access index into one queryable graph: who calls whom,
who writes/reads/mutates which data item, and which functions form a pair that
should mirror each other (encode/decode, save/load, add/remove, ...).
"""

from collections import defaultdict, deque
from typing import Any, Dict, List

from ....core.constants import INTERNAL_FLOW_PATH_MAX_DEPTH
from ....core.lang_util.call_graph_util import CallGraph
from .models import (
    ACCESS_MUTATE,
    ACCESS_READ,
    ACCESS_WRITE,
    ITEM_CODING,
    ITEM_COREDATA,
    ITEM_NOTIFICATION,
    ITEM_PROPERTY,
    PERSISTED_ITEM_TYPES,
    DataItem,
    PairedOperation,
    StateAccess,
    StateAccessIndex,
    item_name_of,
    item_type_of,
)
from .paired_operations import detect_paired_operations


class DataFlowGraph:
    """Calls, state accesses and paired operations for one repository (Phase 3)."""

    def __init__(self, call_graph: CallGraph, index: StateAccessIndex):
        self.call_graph = call_graph
        self.index = index
        self.functions = index.functions
        self.items: Dict[str, DataItem] = {}
        self._accesses_by_item: Dict[str, List[StateAccess]] = defaultdict(list)
        self._accesses_by_function: Dict[str, List[StateAccess]] = defaultdict(list)
        self._build_items()
        self.pairs: List[PairedOperation] = detect_paired_operations(self.items)

    def _build_items(self) -> None:
        for access in self.index.accesses:
            self._accesses_by_item[access.data_item].append(access)
            self._accesses_by_function[access.function].append(access)
            item = self.items.get(access.data_item)
            if item is None:
                item = DataItem(
                    item_id=access.data_item,
                    item_type=item_type_of(access.data_item),
                    owning_class=_owning_class_of_item(access.data_item),
                )
                self.items[access.data_item] = item
            _record_access(item, access)

    # --- lookups -----------------------------------------------------------------

    def writers_of(self, item_id: str) -> List[str]:
        return sorted(set(self.items[item_id].writers)) if item_id in self.items else []

    def readers_of(self, item_id: str) -> List[str]:
        return sorted(set(self.items[item_id].readers)) if item_id in self.items else []

    def mutators_of(self, item_id: str) -> List[str]:
        return sorted(set(self.items[item_id].mutators)) if item_id in self.items else []

    def accesses_to(self, item_id: str) -> List[StateAccess]:
        return list(self._accesses_by_item.get(item_id, []))

    def accesses_by(self, function: str) -> List[StateAccess]:
        return list(self._accesses_by_function.get(function, []))

    def items_touched_by(self, function: str) -> List[str]:
        return sorted({access.data_item for access in self._accesses_by_function.get(function, [])})

    def callers_of(self, function: str) -> List[str]:
        return sorted(self.call_graph.get_incoming_edges(function))

    def callees_of(self, function: str) -> List[str]:
        return sorted(self.call_graph.get_outgoing_edges(function))

    def pairs_for_item(self, item_id: str) -> List[PairedOperation]:
        return [pair for pair in self.pairs if item_id in pair.data_items]

    def paths_between(
        self, writer: str, reader: str, max_depth: int = INTERNAL_FLOW_PATH_MAX_DEPTH
    ) -> List[List[str]]:
        """BFS over call edges from `writer` to `reader`, capped at `max_depth` hops."""
        if writer == reader:
            return [[writer]]
        paths: List[List[str]] = []
        queue = deque([(writer, [writer])])
        while queue:
            node, path = queue.popleft()
            if len(path) - 1 >= max_depth:
                continue
            for callee in self.call_graph.get_outgoing_edges(node):
                if callee in path:
                    continue  # avoid cycles within one path
                next_path = path + [callee]
                if callee == reader:
                    paths.append(next_path)
                else:
                    queue.append((callee, next_path))
        return paths

    # --- serialization -------------------------------------------------------------

    def graph_to_dict(self) -> Dict[str, Any]:
        edges = [
            {"type": "call", "from": caller, "to": callee}
            for caller in sorted(self.call_graph.nodes)
            for callee in sorted(self.call_graph.get_outgoing_edges(caller))
        ]
        edges.extend(_edge_for_access(access) for access in self.index.accesses)
        return {"edges": edges}

    def items_to_dict(self) -> Dict[str, Any]:
        return {item_id: item.to_dict() for item_id, item in sorted(self.items.items())}


def _record_access(item: DataItem, access: StateAccess) -> None:
    bucket = {ACCESS_WRITE: item.writers, ACCESS_READ: item.readers, ACCESS_MUTATE: item.mutators}[access.kind]
    if access.function not in bucket:
        bucket.append(access.function)


def _owning_class_of_item(item_id: str) -> str:
    """`prop:Cart.total` -> `Cart`; items with no class scope (defaults/notification/...) -> `""`."""
    if item_type_of(item_id) not in (ITEM_PROPERTY, ITEM_CODING, ITEM_COREDATA):
        return ""
    name = item_name_of(item_id)
    return name.rsplit(".", 1)[0] if "." in name else ""


def _edge_for_access(access: StateAccess) -> Dict[str, str]:
    """
    Map one state access to a typed graph edge.

    Writes and mutates point from the function to the item (it is the one
    changing); reads point from the item to the function (the function
    depends on it). Persisted items use `persist`/`load` and notifications
    use `post`/`observe` instead of the generic `write`/`read`, so a reader
    of `data_flow_graph.json` can tell a property write from a notification
    post without also inspecting the item id's prefix.
    """
    item_type = item_type_of(access.data_item)
    if access.kind == ACCESS_MUTATE:
        return {"type": "mutate", "from": access.function, "to": access.data_item}
    if access.kind == ACCESS_WRITE:
        if item_type == ITEM_NOTIFICATION:
            edge_type = "post"
        elif item_type in PERSISTED_ITEM_TYPES:
            edge_type = "persist"
        else:
            edge_type = "write"
        return {"type": edge_type, "from": access.function, "to": access.data_item}
    if item_type == ITEM_NOTIFICATION:
        edge_type = "observe"
    elif item_type in PERSISTED_ITEM_TYPES:
        edge_type = "load"
    else:
        edge_type = "read"
    return {"type": edge_type, "from": access.data_item, "to": access.function}
