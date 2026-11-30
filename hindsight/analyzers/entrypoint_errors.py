"""Typed exceptions for analyzer entry-point library methods.

`CodeAnalysisRunner.run`, `TraceAnalysisRunner.run`, and
`DataFlowAnalysisRunner.run` used to call `sys.exit()` on failure, which
bypasses `except Exception` handlers and would terminate a worker process
outright in a long-running service (see
`docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`, Phase 8.5). They raise one of
these instead; only the corresponding `main()` function catches them and
translates them into a process exit code.
"""

from __future__ import annotations

from typing import Optional

from ..core.errors import AnalyzerErrorCode
from ..core.exceptions import AnalysisError


class AnalyzerResultError(AnalysisError):
    """Raised when an analyzer's internal `AnalysisResult` reports an error.

    Carries the `AnalyzerErrorCode` and the user-facing message/action so
    `main()` can print the same diagnostic the library code used to print
    itself before `sys.exit()` was removed from it.
    """

    def __init__(self, error_code: AnalyzerErrorCode, message: str, user_action: Optional[str] = None):
        self.error_code = error_code
        self.user_action = user_action
        super().__init__(message)
