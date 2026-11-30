"""Event-loop blocking probe for `lookup_knowledge` — Phase 1.2 of
`docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`.

`run_lookup_knowledge` (`hindsight/llm/tools/knowledge_tools.py`) now runs
`store.lookup(...)` inside `asyncio.to_thread` rather than directly on the
event loop. `KnowledgeStore` already serializes access with a
`threading.Lock` and opens sqlite with `check_same_thread=False`
(`hindsight/core/knowledge/knowledge_store.py`), so moving it off the loop is
safe.

Reproduced here by monkeypatching `store.lookup` to sleep before delegating,
running under `asyncio` debug mode with a tiny `slow_callback_duration`, and
asserting the loop's own slow-callback warning does NOT fire — a slow sqlite
call must not block any other coroutine scheduled on the same loop.
"""

from __future__ import annotations

import asyncio
import logging
import time

import pytest

from hindsight.core.knowledge import KnowledgeStore
from hindsight.llm.tool_protocol import ToolCall
from hindsight.llm.tools import ToolContext, build_default_registry, knowledge_tool_names

KB_ALLOWED = frozenset(knowledge_tool_names())

# Comfortably above `slow_callback_duration` even on a loaded CI box, and
# comfortably below a flaky test's patience.
_SLOW_CALL_SECONDS = 0.3
_SLOW_CALLBACK_THRESHOLD_SECONDS = 0.05


@pytest.fixture
def store(tmp_path):
    s = KnowledgeStore(db_path=str(tmp_path / "k.db"), repo_name="demo")
    yield s
    s.close()


@pytest.fixture
def tool_ctx(tmp_path):
    return ToolContext(repo_path=str(tmp_path))


def _slow_down_lookup(monkeypatch, store: KnowledgeStore) -> None:
    original_lookup = store.lookup

    def slow_lookup(*args, **kwargs):
        time.sleep(_SLOW_CALL_SECONDS)
        return original_lookup(*args, **kwargs)

    monkeypatch.setattr(store, "lookup", slow_lookup)


def _asyncio_slow_callback_warnings(caplog) -> list:
    return [r for r in caplog.records if r.name == "asyncio" and "took" in r.getMessage()]


@pytest.mark.asyncio
async def test_slow_sqlite_lookup_does_not_block_the_event_loop(
    caplog, monkeypatch, store, tool_ctx
):
    """`store.lookup(...)` runs in a worker thread, so a slow call does not
    trip asyncio's own slow-callback detector on the main loop."""
    loop = asyncio.get_running_loop()
    loop.set_debug(True)
    loop.slow_callback_duration = _SLOW_CALLBACK_THRESHOLD_SECONDS
    _slow_down_lookup(monkeypatch, store)

    # `_run_once` reads `loop._debug` once per handle, at the moment it picks
    # that handle up — before this point the test's own task is already
    # mid-step, so `set_debug` above only takes effect for the *next* handle.
    # Yield once so the call below runs inside a freshly-scheduled, now-timed
    # handle.
    await asyncio.sleep(0)

    reg = build_default_registry(tool_ctx, knowledge_store=store)
    with caplog.at_level(logging.WARNING, logger="asyncio"):
        await reg.execute(
            ToolCall(name="lookup_knowledge", args={"query": "anything"}),
            allowed=KB_ALLOWED,
        )
        # `_run_once` logs the slow-callback warning only after the handle
        # that ran the call above returns — i.e. after this `with` block's
        # own step finishes. Yield once more so that happens before we read
        # `caplog`, if it was ever going to happen at all.
        await asyncio.sleep(0)

    assert not _asyncio_slow_callback_warnings(caplog), (
        "a slow store.lookup() call must run off the event loop via "
        "asyncio.to_thread, not block it"
    )


@pytest.mark.asyncio
async def test_concurrent_coroutine_keeps_running_during_slow_lookup(
    monkeypatch, store, tool_ctx
):
    """A second coroutine scheduled on the same loop keeps making progress
    while a slow `lookup_knowledge` call is in flight — proof the sqlite call
    really is off the loop, not just fast enough to dodge the debug-mode
    threshold above."""
    _slow_down_lookup(monkeypatch, store)
    reg = build_default_registry(tool_ctx, knowledge_store=store)

    ticks = 0

    async def _ticker() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.01)

    ticker_task = asyncio.create_task(_ticker())
    try:
        await reg.execute(
            ToolCall(name="lookup_knowledge", args={"query": "anything"}),
            allowed=KB_ALLOWED,
        )
    finally:
        ticker_task.cancel()

    # If the lookup blocked the loop for its full ~0.3s duration, the ticker
    # would have had no chance to run at all during that window.
    assert ticks >= 2
