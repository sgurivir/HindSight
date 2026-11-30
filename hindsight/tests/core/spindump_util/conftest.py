"""Shared fixtures for the `spindump_util` tests.

`fixture_spindump.txt` is a hand-built 2-process / 4-thread spindump that
covers the shapes the parser must handle — an idle thread, a thread blocked
in product code, a branching thread, an unsymbolicated frame, a kernel `*`
frame, a `(suspended)` process header, and a `<patched truncated backtrace>`
marker — so the tests don't depend on the 124k-line real file.

`REAL_SPINDUMP_PATH` points at that real file. Tests that assert measured
rates against it are skipped when it isn't present, so the suite still runs
on a machine without the sample data.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hindsight.core.spindump_util import parse_spindump

FIXTURE_PATH = Path(__file__).parent / "fixture_spindump.txt"

# The 124k-line spindump the plan's measurements were taken from. Optional.
REAL_SPINDUMP_PATH = Path(
    os.environ.get(
        "HINDSIGHT_TEST_SPINDUMP",
        os.path.expanduser("~/bugs/spindumps/spindump.4.txt"),
    )
)

requires_real_spindump = pytest.mark.skipif(
    not REAL_SPINDUMP_PATH.exists(),
    reason=f"real spindump not available at {REAL_SPINDUMP_PATH}",
)


@pytest.fixture(scope="session")
def fixture_report():
    """The parsed checked-in fixture spindump."""
    return parse_spindump(str(FIXTURE_PATH))


@pytest.fixture(scope="session")
def abm_helper(fixture_report):
    """The `abm-helper` process: 3 threads, mixed idle / blocked / branching."""
    return next(p for p in fixture_report.processes if p.name == "abm-helper")


@pytest.fixture(scope="session")
def runningboardd(fixture_report):
    """The `runningboardd` process: one single-branch parked worker thread."""
    return next(p for p in fixture_report.processes if p.name == "runningboardd")


@pytest.fixture(scope="session")
def real_report():
    """The full real spindump, parsed once per session (skipped if absent)."""
    if not REAL_SPINDUMP_PATH.exists():
        pytest.skip(f"real spindump not available at {REAL_SPINDUMP_PATH}")
    return parse_spindump(str(REAL_SPINDUMP_PATH))
