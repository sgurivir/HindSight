"""
Code navigation tools for the internal-flow LLM phases (`--check-data-flows`).

`CodeNavigationServer` and the tool list the security prompts depend on stay
unchanged (see `docs/INTERNAL_FLOWS_PLAN.md`, "Compatibility with other
analyzers"). This subclass adds four tools on top of it:

- `get_state_accesses`: every state access already found for one function.
- `get_item_writers` / `get_item_readers`: the functions that write or read one data item.
- `get_function_contract`: the contract already produced for one function, if any.

With a `knowledge` toolset (`data_flow/knowledge_toolset.py`), it also offers
`lookup_knowledge` and `store_knowledge`, so every internal-flow LLM phase can
reuse and record what earlier analyses learned.

`contracts` is the live dict the Phase 4 pipeline step fills in as it runs, so
a function's contract tool can see contracts already produced earlier in the
same run.
"""

import json
from typing import TYPE_CHECKING, Any, Dict, Optional

from ....core.lang_util.call_graph_util import CallGraph
from ....core.lang_util.code_navigation import CodeNavigationServer

if TYPE_CHECKING:
    # Phase 3 module; not imported at runtime so this module loads even before
    # `data_flow_graph.py` exists. Tests pass a fake object with the same methods.
    from .data_flow_graph import DataFlowGraph

_EXTRA_TOOL_DESCRIPTIONS = """
8. get_state_accesses: Get every state access (reads, writes, mutations) already found for a function.
   ```json {"tool": "get_state_accesses", "symbol_id": "<function_name>"}```

9. get_item_writers: Get every function that writes a data item.
   ```json {"tool": "get_item_writers", "item": "<item_id>"}```

10. get_item_readers: Get every function that reads a data item.
   ```json {"tool": "get_item_readers", "item": "<item_id>"}```

11. get_function_contract: Get the contract already produced for a function, if any.
   ```json {"tool": "get_function_contract", "symbol_id": "<function_name>"}```
"""


class InternalFlowNavigationServer(CodeNavigationServer):
    """`CodeNavigationServer` plus the Phase 4 state-access, item and contract tools."""

    def __init__(
        self,
        *,
        repo_path: str,
        call_graph_data: Any,
        call_graph: CallGraph,
        data_flow_graph: "DataFlowGraph",
        contracts: Dict[str, Dict[str, Any]],
        knowledge: Optional[Any] = None,
    ):
        super().__init__(repo_path, call_graph_data, graph=call_graph)
        self.data_flow_graph = data_flow_graph
        self.contracts = contracts
        # A `KnowledgeToolset` (or None): lookup_knowledge / store_knowledge.
        self.knowledge = knowledge

    # ------------------------------------------------------------------
    # New tool implementations
    # ------------------------------------------------------------------

    def get_state_accesses(self, symbol_id: str) -> str:
        accesses = self.data_flow_graph.accesses_by(symbol_id)
        if not accesses and symbol_id not in self.data_flow_graph.functions:
            return json.dumps({"error": f"Symbol '{symbol_id}' not found"})
        return json.dumps({
            "function": symbol_id,
            "accesses": [
                {"data_item": a.data_item, "kind": a.kind, "line": a.line, "snippet": a.snippet}
                for a in accesses
            ],
        })

    def get_item_writers(self, item_id: str) -> str:
        if item_id not in self.data_flow_graph.items:
            return json.dumps({"error": f"Data item '{item_id}' not found"})
        return json.dumps({"item": item_id, "writers": self.data_flow_graph.writers_of(item_id)})

    def get_item_readers(self, item_id: str) -> str:
        if item_id not in self.data_flow_graph.items:
            return json.dumps({"error": f"Data item '{item_id}' not found"})
        return json.dumps({"item": item_id, "readers": self.data_flow_graph.readers_of(item_id)})

    def get_function_contract(self, symbol_id: str) -> str:
        contract = self.contracts.get(symbol_id)
        if contract is None:
            return json.dumps({"error": f"No contract yet for '{symbol_id}'"})
        return json.dumps(contract)

    # ------------------------------------------------------------------
    # Prompt + dispatch helpers
    # ------------------------------------------------------------------

    def get_tool_descriptions(self) -> str:
        """Base tool descriptions (unchanged), the four tools this subclass adds, and the knowledge tools."""
        descriptions = super().get_tool_descriptions() + _EXTRA_TOOL_DESCRIPTIONS
        if self.knowledge is not None:
            descriptions += "\n" + self.knowledge.get_tool_descriptions()
        return descriptions

    def execute_tool(self, tool_name: str, params: Dict[str, Any]) -> str:
        if self.knowledge is not None and tool_name in self.knowledge.TOOL_NAMES:
            return self.knowledge.execute_tool(tool_name, params)
        dispatch = {
            "get_state_accesses": lambda p: self.get_state_accesses(p.get("symbol_id", "")),
            "get_item_writers": lambda p: self.get_item_writers(p.get("item", "")),
            "get_item_readers": lambda p: self.get_item_readers(p.get("item", "")),
            "get_function_contract": lambda p: self.get_function_contract(p.get("symbol_id", "")),
        }
        handler = dispatch.get(tool_name)
        if handler is None:
            return super().execute_tool(tool_name, params)
        return handler(params)
