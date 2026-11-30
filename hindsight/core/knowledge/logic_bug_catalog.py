#!/usr/bin/env python3
"""
Logic Bug Catalog — In-memory index of logic-bug categories loaded from
logic_bug_catalog.yaml.

Used by Phase 7 of `--check-data-flows` (`LogicFlowChecker`): the LLM looks
up a category's description and what to look for before reporting a finding in
that category. Modeled on `CWEStore`.
"""

import json
import os
from typing import Any, Dict, List, Optional

import yaml

from ...utils.log_util import get_logger

logger = get_logger(__name__)

_CATALOG_FILE = os.path.join(os.path.dirname(__file__), "logic_bug_catalog.yaml")


class LogicBugCategory:
    """Single logic-bug category with searchable fields."""

    __slots__ = ("id", "name", "description", "examples", "look_for")

    def __init__(self, data: Dict[str, Any]):
        self.id: str = data["id"]
        self.name: str = data["name"]
        self.description: str = data.get("description", "").strip()
        self.examples: List[str] = list(data.get("examples", []))
        self.look_for: List[str] = list(data.get("look_for", []))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "examples": self.examples,
            "look_for": self.look_for,
        }

    @property
    def searchable_text(self) -> str:
        return " ".join([self.id, self.name, self.description, *self.examples, *self.look_for]).lower()


class LogicBugCatalog:
    """
    In-memory logic-bug catalog with keyword search.

    Loads once from logic_bug_catalog.yaml. Intended to be instantiated once
    per analysis run and passed to `LogicFlowChecker`.
    """

    TOOL_NAMES = {"list_logic_bug_categories", "get_logic_bug_category", "search_logic_bugs"}

    def __init__(self, catalog_path: Optional[str] = None):
        self._categories: List[LogicBugCategory] = []
        self._by_id: Dict[str, LogicBugCategory] = {}
        self._load(catalog_path or _CATALOG_FILE)

    def _load(self, path: str) -> None:
        if not os.path.exists(path):
            logger.warning(f"Logic bug catalog not found at {path}")
            return

        with open(path, "r") as f:
            data = yaml.safe_load(f)

        for entry in data.get("categories", []):
            category = LogicBugCategory(entry)
            self._categories.append(category)
            self._by_id[category.id] = category

        logger.info(f"Logic bug catalog loaded: {len(self._categories)} categories")

    @property
    def category_ids(self) -> List[str]:
        return [c.id for c in self._categories]

    def list_categories(self) -> List[Dict[str, Any]]:
        """Return every category's id, name and description (no examples/look_for)."""
        return [{"id": c.id, "name": c.name, "description": c.description} for c in self._categories]

    def get_category(self, category_id: str) -> Optional[Dict[str, Any]]:
        """Return the full entry (description, examples, look_for) for one category id."""
        category = self._by_id.get(category_id)
        return category.to_dict() if category else None

    def search(self, query: str, max_results: int = 10) -> List[Dict[str, Any]]:
        """Keyword search across category name, description, examples and look_for."""
        keywords = [k.lower() for k in query.split() if k.strip()]
        if not keywords:
            return []

        scored: List[tuple] = []
        for category in self._categories:
            text = category.searchable_text
            matches = sum(1 for kw in keywords if kw in text)
            if matches > 0:
                fraction = matches / len(keywords)
                scored.append((fraction, matches, category))

        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [c.to_dict() for _, _, c in scored[:max_results]]

    # --- Tool dispatch interface -------------------------------------------------

    def execute_tool(self, tool_name: str, params: Dict[str, Any]) -> str:
        """Execute a logic-bug catalog tool by name. Returns a JSON string."""
        dispatch = {
            "list_logic_bug_categories": lambda p: json.dumps(self.list_categories(), indent=2),
            "get_logic_bug_category": lambda p: json.dumps(
                self.get_category(p.get("id", "")) or {"error": f"Unknown logic bug category: {p.get('id', '')}"},
                indent=2,
            ),
            "search_logic_bugs": lambda p: json.dumps(
                self.search(p.get("query", ""), max_results=int(p.get("max_results", 10))),
                indent=2,
            ),
        }
        handler = dispatch.get(tool_name)
        if handler is None:
            return json.dumps({"error": f"Unknown logic bug tool: {tool_name}"})
        return handler(params)

    def get_tool_descriptions(self) -> str:
        """Return formatted tool descriptions for inclusion in LLM prompts."""
        return """Available logic-bug catalog tools:

1. list_logic_bug_categories: List every logic-bug category with its id and short description.
   ```json {"tool": "list_logic_bug_categories"}```

2. get_logic_bug_category: Get the full entry (description, examples, what to look for) for one category id.
   ```json {"tool": "get_logic_bug_category", "id": "contract_mismatch"}```

3. search_logic_bugs: Search categories by keyword. Returns matching categories ranked by keyword match.
   ```json {"tool": "search_logic_bugs", "query": "<keywords>", "max_results": 10}```
"""
