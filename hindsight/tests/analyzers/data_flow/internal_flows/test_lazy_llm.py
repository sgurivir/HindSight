"""Tests for lazy_llm.py — the LLM client opens only on the first request."""

import asyncio
from contextlib import asynccontextmanager

from hindsight.analyzers.data_flow.internal_flows.lazy_llm import LazyLLM


def _opener(events):
    @asynccontextmanager
    async def open_llm():
        events.append("open")

        async def request(system_prompt, messages):
            return f"answer:{messages[0]['content']}"

        try:
            yield request
        finally:
            events.append("close")

    return open_llm


def test_no_request_never_opens_the_client():
    events = []

    async def run():
        async with LazyLLM(_opener(events)) as llm:
            assert not llm.opened

    asyncio.run(run())
    assert events == []


def test_concurrent_first_requests_open_one_client_and_close_it():
    events = []

    async def run():
        async with LazyLLM(_opener(events)) as llm:
            answers = await asyncio.gather(
                *(llm.request("system", [{"role": "user", "content": str(i)}]) for i in range(5))
            )
            assert llm.opened
            return answers

    answers = asyncio.run(run())
    assert answers == [f"answer:{i}" for i in range(5)]
    assert events == ["open", "close"]
