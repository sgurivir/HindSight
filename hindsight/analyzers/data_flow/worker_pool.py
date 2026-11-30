"""
Bounded async worker pool for the data-flow LLM phases.

At most `max_workers` items are handled at once, inside one `asyncio.TaskGroup`,
so cancellation stops every worker and no task outlives the call. Shared by
the internal-flow phases (`internal_flows/`) and the external-input, sink and
flow-vulnerability analyzers.
"""

import asyncio
from typing import Awaitable, Callable, Iterable, TypeVar

T = TypeVar("T")


async def run_bounded(
    items: Iterable[T],
    handle: Callable[[T], Awaitable[None]],
    max_workers: int,
) -> None:
    """
    Call `handle(item)` for every item with at most `max_workers` running at once.

    `handle` must catch its own errors (except `asyncio.CancelledError`); an
    uncaught exception cancels the remaining work and propagates.
    """
    pending = list(items)
    if not pending:
        return
    iterator = iter(pending)

    async def _worker() -> None:
        for item in iterator:
            await handle(item)

    async with asyncio.TaskGroup() as group:
        for _ in range(max(1, min(max_workers, len(pending)))):
            group.create_task(_worker())
