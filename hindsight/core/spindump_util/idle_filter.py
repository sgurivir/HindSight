"""Idle-thread filtering — a cheap non-LLM pre-pass over parsed spindump data.

Most threads in a system-wide spindump are parked waiting for their next
event. Sending all of them to the LLM is mostly wasted spend, so this filter
runs **before** work items are built.

The rule was derived by measuring a real 1951-thread spindump, not assumed.
Two candidate discriminators were prototyped:

| Rule                                                          | Dropped   | Verdict  |
|---------------------------------------------------------------|-----------|----------|
| Leaf is a parked kernel symbol AND no non-system frame anywhere | 456 (23%) | Rejected |
| **Every** root→leaf branch parked AND through an event-wait     | 792 (41%) | Adopted  |

The first rule keeps a thread if *any* frame is non-system, but an idle
runloop in a product daemon still has product frames near the root (`main`,
the daemon's own `start`), so it retained ~370 plainly-parked threads. A
thread blocked in `__CFRunLoopServiceMachPort` or `__workq_kernreturn` is by
definition waiting for work regardless of what called it.

The rule: drop a thread when **every** root→leaf branch satisfies all three:

  1. The leaf frame symbol is a known parked-kernel wait.
  2. The branch passes through an event-wait frame.
  3. The leaf is not marked `(runnable)` / `(running)` — that marker means the
     thread was on-CPU at sample time, so it is never idle.

"Every branch" is what makes this safe. A thread with one parked branch and
one active branch is kept, because the active branch is where a finding
would live.

Load-bearing case: the `abm-helper` main thread has 498 samples parked in
`ipc_mqueue_receive_continue` and 2 samples in
`abm::HelperServerInternal::isBusy()` → `_dispatch_group_wait_slow` →
`ulock_wait`. That second branch is a real main-thread-blocking finding, and
`ulock_wait_continue` is deliberately **absent** from `PARKED_LEAF_SYMBOLS`
for exactly this reason: a thread blocked on a lock or dispatch group is
*stuck*, not idle.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence, Tuple

from ...utils.log_util import get_logger
from .spindump_parser import SpindumpProcess, SpindumpThread

logger = get_logger(__name__)


# Leaf symbols that mean "this thread is parked in the kernel waiting".
# Derived from the top-25 leaf-symbol census of the sample spindump.
# NOTE: `ulock_wait` / `ulock_wait_continue` are intentionally NOT here —
# a thread blocked on a lock or dispatch group is stuck, not idle.
PARKED_LEAF_SYMBOLS = frozenset(
    {
        "ipc_mqueue_receive_continue",
        "thread_suspended",
        "_sleep_continue",
        "psynch_cvcontinue",
        "semaphore_wait_continue",
        "workq_unpark_continue",
        "machine_idle",
        "idle_thread",
        "thread_block_reason",
        "machine_switch_context",
        "thread_preempted",
        "IOWorkLoop::threadMain()",
    }
)

# Frames that mean "this branch is an event loop waiting for its next event".
EVENT_WAIT_FRAMES = frozenset(
    {
        "__CFRunLoopServiceMachPort",
        "__CFRunLoopRun",
        "kevent",
        "kevent_id",
        "kevent_qos",
        "_dispatch_event_loop_drain",
        "__workq_kernreturn",
        "start_wqthread",
        "_pthread_wqthread",
    }
)


@dataclass(frozen=True)
class IdleFilterStats:
    """What one `filter_idle_threads` call dropped, for per-process logging."""

    total: int = 0
    kept: int = 0
    dropped_idle: int = 0
    dropped_low_samples: int = 0

    def summary(self) -> str:
        parts = [f"kept {self.kept}/{self.total} threads"]
        if self.dropped_idle:
            parts.append(f"{self.dropped_idle} idle")
        if self.dropped_low_samples:
            parts.append(f"{self.dropped_low_samples} below sample floor")
        return "; dropped ".join(parts) if len(parts) > 1 else parts[0]


def is_idle_thread(thread: SpindumpThread) -> bool:
    """True when every root→leaf branch of `thread` is parked in an event wait.

    A thread with no frames at all is treated as idle — there is nothing to
    analyze and no evidence of work.
    """
    branches = list(thread.branches())
    if not branches:
        return True
    return all(_is_parked_branch(branch) for branch in branches)


def _is_parked_branch(branch: Sequence) -> bool:
    leaf = branch[-1]
    if leaf.is_runnable:
        return False  # on-CPU at sample time — never idle
    if leaf.symbol not in PARKED_LEAF_SYMBOLS:
        return False
    return any(frame.symbol in EVENT_WAIT_FRAMES for frame in branch)


def filter_idle_threads(
    process: SpindumpProcess,
    *,
    skip_idle: bool = True,
    min_samples: int = 1,
) -> Tuple[List[SpindumpThread], IdleFilterStats]:
    """Return the threads of `process` worth sending to the LLM, plus stats.

    Pure function over parsed data — no config object, no I/O — so it is
    directly testable against a real spindump.

    `skip_idle=False` keeps parked threads (the `--no-skip-idle-threads` /
    `"skip_idle_threads": false` path). `min_samples` is an independent
    sample-count floor that applies either way.
    """
    kept: List[SpindumpThread] = []
    dropped_idle = 0
    dropped_low_samples = 0

    for thread in process.threads:
        if thread.samples < max(0, min_samples):
            dropped_low_samples += 1
            continue
        if skip_idle and is_idle_thread(thread):
            dropped_idle += 1
            continue
        kept.append(thread)

    stats = IdleFilterStats(
        total=len(process.threads),
        kept=len(kept),
        dropped_idle=dropped_idle,
        dropped_low_samples=dropped_low_samples,
    )
    if stats.dropped_idle or stats.dropped_low_samples:
        logger.info(f"[{process.display_name}] idle filter: {stats.summary()}")
    return kept, stats


__all__ = [
    "EVENT_WAIT_FRAMES",
    "IdleFilterStats",
    "PARKED_LEAF_SYMBOLS",
    "filter_idle_threads",
    "is_idle_thread",
]
