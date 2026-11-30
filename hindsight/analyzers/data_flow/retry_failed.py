"""Shared retry-after-backoff helper for data-flow LLM analysis passes.

Both the external-input and sink analysis passes in `data_flow_analyzer.py` run
an `analyze_all` batch, then retry only the functions whose result reason
indicates an LLM/rate-limit failure, after a fixed backoff. This module gives
both passes one implementation instead of two near-identical copies.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Set, Tuple

RETRY_BACKOFF_SECONDS = 60.0


async def retry_failed_analysis(
    *,
    analyzer: Any,
    results: Dict[str, Tuple],
    failed_reasons: Set[str],
    build_retry_analyzer: Callable[[], Any],
    logger: logging.Logger,
    label: str,
    backoff_seconds: float = RETRY_BACKOFF_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Retry functions whose result reason indicates an LLM/rate-limit failure.

    `results` values are `(flag, reason, extra)` tuples, matching both the
    external-input and sink analyzers. Mutates `results` in place with the
    retry outcomes and merges them into `analyzer._results` so callers that
    read it afterward (e.g. for call-tree annotation) see the retried values.

    No-op when nothing failed, so the backoff sleep only happens when needed.
    """
    failed_functions = [
        func for func, (_, reason, _) in results.items()
        if reason in failed_reasons or reason.startswith("Error:")
    ]
    if not failed_functions:
        return

    logger.info(
        f"Retrying {len(failed_functions)} failed {label} functions "
        f"after {backoff_seconds:.0f}s backoff..."
    )
    await sleep(backoff_seconds)

    retry_analyzer = build_retry_analyzer()
    retry_results = await retry_analyzer.analyze_all(failed_functions)
    for func, result in retry_results.items():
        results[func] = result
    analyzer._results.update(retry_results)
