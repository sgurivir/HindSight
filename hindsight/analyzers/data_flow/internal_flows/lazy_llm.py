"""
Opens the LLM client on the first request instead of at the start of the run.

On a rerun where every contract, logic check and verification is cached, no
request is made, so no LLM client (and no connection) is opened at all.
"""

import asyncio
from contextlib import AsyncExitStack
from typing import AsyncContextManager, Callable, Dict, List, Optional

from ..llm_conversation import LLMRequestFn


class LazyLLM:
    """
    An `async with` scope whose `request` has the `LLMRequestFn` signature.

    The opener runs once, on the first `request`; the opened client is closed
    when the scope exits. Concurrent first requests share one client.
    """

    def __init__(self, open_llm: Callable[[], AsyncContextManager[LLMRequestFn]]):
        self._open_llm = open_llm
        self._stack = AsyncExitStack()
        self._request_fn: Optional[LLMRequestFn] = None
        self._lock = asyncio.Lock()

    @property
    def opened(self) -> bool:
        return self._request_fn is not None

    async def __aenter__(self) -> "LazyLLM":
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self._stack.aclose()

    async def request(self, system_prompt: str, messages: List[Dict[str, str]]) -> str:
        if self._request_fn is None:
            async with self._lock:
                if self._request_fn is None:
                    self._request_fn = await self._stack.enter_async_context(self._open_llm())
        return await self._request_fn(system_prompt, messages)
