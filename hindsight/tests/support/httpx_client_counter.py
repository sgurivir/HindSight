"""Test-only probe: count `httpx.AsyncClient` instantiations.

Part of the Phase 0 regression safety net in
`docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`. `hindsight/llm/client.py`
creates exactly one `httpx.AsyncClient` per `AsyncLLMClient` (lazily, in
`_ensure_http`); `hindsight/llm/sync_bridge.py` and
`hindsight/orchestration/pipeline_security.py` each create a fresh
`AsyncLLMClient` per call. Patching `httpx.AsyncClient.__init__` is the one
seam every one of those call sites funnels through, so a single counter can
answer "how many real HTTP clients did this run create?" regardless of which
code path created them.

Optionally forces every constructed client onto a `httpx.MockTransport`, so
tests that drive real `send()` calls through the counted clients never touch
the network.
"""

from __future__ import annotations

from typing import Callable, Optional

import httpx

HandlerFn = Callable[[httpx.Request], httpx.Response]


class HttpxClientCounter:
    """Counts `httpx.AsyncClient()` constructions while installed.

    Construct via the `httpx_client_counter` pytest fixture, not directly.
    """

    def __init__(self) -> None:
        self.count = 0

    def install(self, monkeypatch, *, handler: Optional[HandlerFn] = None) -> None:
        """Patch `httpx.AsyncClient.__init__` for the lifetime of `monkeypatch`.

        If `handler` is given, every constructed client is pinned to a fresh
        `httpx.MockTransport(handler)` (unless the caller already passed its
        own `transport=`), so `send()`/`post()` calls resolve locally with no
        network access.
        """
        original_init = httpx.AsyncClient.__init__
        counter = self

        def counting_init(self_client: httpx.AsyncClient, *args, **kwargs):
            counter.count += 1
            if handler is not None:
                kwargs.setdefault("transport", httpx.MockTransport(handler))
            original_init(self_client, *args, **kwargs)

        monkeypatch.setattr(httpx.AsyncClient, "__init__", counting_init)
