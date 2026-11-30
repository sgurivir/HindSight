"""
Knowledge store tools for the data flow LLM phases.

The data flow tool loops are synchronous (`execute_tool(name, params) -> str`,
run in a worker thread), so this adapter exposes `lookup_knowledge` and
`store_knowledge` in that shape, next to the code-navigation, CWE and
logic-bug-catalog tools. The tool bodies are the ones the async code pipeline
uses (`llm/tools/knowledge_tools.py`).

Data flow knowledge is stored under the `code` subject, so the data flow
analyzer and the code analyzer share function summaries and invariants.
"""

import os
from typing import Any, Dict, Optional

from ...core.knowledge import KnowledgeStore
from ...core.prompts.prompt_files import read_prompt_file
from ...llm.tools.knowledge_tools import run_lookup_knowledge, run_store_knowledge
from ...utils.log_util import get_logger

logger = get_logger(__name__)

KNOWLEDGE_SUBJECT = "code"
KNOWLEDGE_DB_FILE = "knowledge.db"


class KnowledgeToolset:
    """`lookup_knowledge` and `store_knowledge` with a synchronous `execute_tool`."""

    TOOL_NAMES = frozenset({"lookup_knowledge", "store_knowledge"})

    def __init__(self, store: Optional[KnowledgeStore], subject: str = KNOWLEDGE_SUBJECT):
        self.store = store
        self.subject = subject

    def get_tool_descriptions(self) -> str:
        return read_prompt_file("data_flow/knowledgeToolDescriptions.md")

    def execute_tool(self, tool_name: str, params: Dict[str, Any]) -> str:
        if tool_name == "lookup_knowledge":
            return run_lookup_knowledge(self.store, self.subject, params)
        if tool_name == "store_knowledge":
            return run_store_knowledge(self.store, self.subject, params)
        raise ValueError(f"Not a knowledge tool: {tool_name}")


def open_knowledge_store(artifacts_dir: str, repo_name: str) -> Optional[KnowledgeStore]:
    """
    Open the per-repo knowledge store at `<artifacts_dir>/knowledge.db`.

    Returns None (and logs a warning) if the store cannot be opened; the
    analysis then runs without it.
    """
    db_path = os.path.join(artifacts_dir, KNOWLEDGE_DB_FILE)
    try:
        return KnowledgeStore(db_path=db_path, repo_name=repo_name)
    except Exception as exc:  # noqa: BLE001 — never let store failure stop a run
        logger.warning(f"Knowledge store unavailable at {db_path}: {exc}. Continuing without it.")
        return None
