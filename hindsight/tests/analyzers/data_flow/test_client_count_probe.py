"""Client-count probe for the data-flow analyzer — Phase 0 of
`docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`.

`data_flow_analyzer.py` runs `asyncio.run(...)` four times (external-input
classification, sink classification, flow-vulnerability analysis, and the
internal-flow pipeline), each opening its own `open_security_llm(...)`
context (`hindsight/orchestration/pipeline_security.py:476,687,1027,1120`).
`open_security_llm` is `async with AsyncLLMClient(client_config) as client:`,
and `AsyncLLMClient.__aenter__` eagerly creates the `httpx.AsyncClient` (no
need to actually `send()` anything to observe it) — so entering that context
four times, matching the four call sites, is the narrowest real reproduction
of "4 separate clients in 4 separate `asyncio.run` calls" without driving the
full `DataFlowAnalyzer.run()` (which needs a populated call graph, merged
flows, and LLM-shaped verdicts at every stage).

Phase 2.3 replaces this with one `async def _run_llm_stages(...)` that opens
a single `AsyncLLMClient` for all four stages inside one `asyncio.run`.
"""

from __future__ import annotations

import pytest

from hindsight.orchestration.pipeline_security import open_security_llm


@pytest.mark.asyncio
async def test_four_asyncio_run_stages_create_four_separate_http_clients(httpx_client_counter):
    counter = httpx_client_counter()
    config = {"api_end_point": "http://fake", "model": "claude-sonnet-4-5"}

    # Mirrors data_flow_analyzer.py's 4 independent `asyncio.run(...)` calls —
    # external input, sink classification, flow vulnerability, internal flows —
    # each opening its own `open_security_llm(...)`.
    for _ in range(4):
        async with open_security_llm(api_key="dummy", config=config):
            pass

    assert counter.count == 4
