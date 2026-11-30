"""
Shared helper for injecting prior `KnowledgeStore` learnings into data-flow
LLM prompts, on top of `orchestration/prior_knowledge.py`.

Every data-flow LLM stage (flow vulnerability, external input, sink
classification, internal-flow logic checks and verification) looks up prior
learnings for the functions it is about to analyze, in `asyncio.to_thread`,
and adds the returned block to its user prompt. This module gives them all
one implementation of "turn a list of function names into a block or None".
"""

from __future__ import annotations

from typing import Iterable, Optional

from ...core.knowledge import KnowledgeStore
from ...orchestration.prior_knowledge import aformat_prior_knowledge_for_functions


async def prior_knowledge_block(
    store: Optional[KnowledgeStore], subject: str, functions: Iterable[str]
) -> Optional[str]:
    """Prior learnings for the given function names, or None.

    Dedupes `functions` while preserving order; functions with no file path or
    checksum context are looked up by name only. Respects the 12-entry total
    cap of `aformat_prior_knowledge_for_functions`.
    """
    if store is None:
        return None
    names = [(name, None, None) for name in dict.fromkeys(name for name in functions if name)]
    if not names:
        return None
    return await aformat_prior_knowledge_for_functions(store, subject, names)
