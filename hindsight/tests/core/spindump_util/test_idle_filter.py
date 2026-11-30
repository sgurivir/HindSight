"""Tests for `idle_filter` — the cheap non-LLM pre-pass that drops parked threads.

The load-bearing cases, each derived from measuring a real spindump:

  - A single-branch parked thread is dropped.
  - The `abm-helper`-shaped thread (one parked branch + one branch blocked in
    product code via `ulock_wait`) is KEPT — that second branch is a real
    main-thread-blocking finding.
  - A `(runnable)` leaf is never idle, even when every other test passes.
  - A config that omits `skip_idle_threads` entirely still filters (guards the
    `.get(..., True)` default that the analyzer must use).
"""

from __future__ import annotations

import logging

import pytest

from hindsight.core.spindump_util import (
    IdleFilterStats,
    filter_idle_threads,
    is_idle_thread,
    parse_spindump_text,
)
from hindsight.core.spindump_util.idle_filter import (
    EVENT_WAIT_FRAMES,
    PARKED_LEAF_SYMBOLS,
)

from .conftest import requires_real_spindump


def _one_thread(frame_lines: str, *, header: str = "500 samples (1-500)    priority 4 (base 4)"):
    """Parse a single-process, single-thread spindump from raw frame lines."""
    report = parse_spindump_text(
        "Process:  demo [1]\n"
        "Path:             /usr/libexec/demo\n"
        "Num threads:      1\n"
        "\n"
        f"  Thread 0x1    {header}\n"
        f"{frame_lines}"
    )
    return report.processes[0], report.processes[0].threads[0]


# ----------------------------------------------------------------------
# The rule, case by case
# ----------------------------------------------------------------------


def test_single_branch_parked_thread_is_dropped(runningboardd):
    """`start_wqthread` → `_pthread_wqthread` → `*workq_unpark_continue`."""
    worker = runningboardd.threads[0]
    assert is_idle_thread(worker) is True

    kept, stats = filter_idle_threads(runningboardd)
    assert kept == []
    assert stats == IdleFilterStats(total=1, kept=0, dropped_idle=1, dropped_low_samples=0)


def test_abm_helper_shaped_thread_is_kept(abm_helper):
    """498 samples parked + 2 samples blocked on a dispatch group in product code.

    `ulock_wait` is deliberately absent from `PARKED_LEAF_SYMBOLS`: a thread
    blocked on a lock or dispatch group is *stuck*, not idle. Dropping this
    thread would discard a real main-thread-blocking finding.
    """
    main = abm_helper.threads[0]
    assert is_idle_thread(main) is False

    branches = list(main.branches())
    assert len(branches) == 2
    # One branch parked, one blocked — "every branch" is what keeps this safe.
    assert branches[0][-1].symbol == "ipc_mqueue_receive_continue"
    assert branches[1][-1].symbol == "ulock_wait"
    assert "ulock_wait" not in PARKED_LEAF_SYMBOLS
    assert "ulock_wait_continue" not in PARKED_LEAF_SYMBOLS


def test_sibling_runloop_thread_is_dropped(abm_helper):
    """`ABM.Trace.RunLoop` has a single parked branch → DROP, unlike its sibling."""
    runloop = abm_helper.threads[1]
    assert runloop.name == "ABM.Trace.RunLoop"
    assert is_idle_thread(runloop) is True


def test_active_thread_is_kept(abm_helper):
    encoder = abm_helper.threads[2]
    assert is_idle_thread(encoder) is False


def test_runnable_leaf_is_never_idle():
    """The `(runnable)` marker means on-CPU at sample time.

    Without this guard the thread below would be dropped: its leaf is a parked
    kernel symbol and its branch passes through `__CFRunLoopServiceMachPort`.
    """
    _, thread = _one_thread(
        "  500  __CFRunLoopRun + 0 (CoreFoundation + 4) [0x1]\n"
        "    500  __CFRunLoopServiceMachPort + 0 (CoreFoundation + 8) [0x2]\n"
        "     *500  ipc_mqueue_receive_continue + 0 (mach.development.t1 + 12) [0x3] (runnable)\n"
    )
    leaf = next(f for f in thread.walk_frames() if not f.children)
    assert leaf.symbol in PARKED_LEAF_SYMBOLS
    assert leaf.is_runnable is True
    assert is_idle_thread(thread) is False


def test_parked_leaf_without_event_wait_frame_is_kept():
    """Rule 2: the branch must pass through an event-wait frame.

    A thread parked in `thread_block_reason` under product code is not
    demonstrably waiting for its next event, so it survives.
    """
    _, thread = _one_thread(
        "  500  MyDaemonMain + 0 (demo + 4) [0x1]\n"
        "    500  MyCustomWait + 0 (demo + 8) [0x2]\n"
        "     *500  thread_block_reason + 0 (mach.development.t1 + 12) [0x3]\n"
    )
    leaf = next(f for f in thread.walk_frames() if not f.children)
    assert leaf.symbol in PARKED_LEAF_SYMBOLS
    assert not any(f.symbol in EVENT_WAIT_FRAMES for f in thread.walk_frames())
    assert is_idle_thread(thread) is False


def test_event_wait_frame_without_parked_leaf_is_kept():
    """Rule 1: the leaf must be a known parked-kernel wait."""
    _, thread = _one_thread(
        "  500  __CFRunLoopRun + 0 (CoreFoundation + 4) [0x1]\n"
        "    500  __CFRUNLOOP_IS_CALLING_OUT_TO_A_TIMER__ + 0 (CoreFoundation + 8) [0x2]\n"
        "      500  MyExpensiveTimerWork + 0 (demo + 12) [0x3]\n"
    )
    assert is_idle_thread(thread) is False


def test_thread_with_no_frames_is_idle():
    _, thread = _one_thread("")
    assert list(thread.branches()) == []
    assert is_idle_thread(thread) is True


def test_one_active_branch_rescues_a_mostly_parked_thread():
    """"Every branch" is the safety property — one active branch keeps the thread."""
    _, thread = _one_thread(
        "  500  start + 0 (demo + 4) [0x1]\n"
        "    498  __CFRunLoopServiceMachPort + 0 (CoreFoundation + 8) [0x2]\n"
        "     *498  ipc_mqueue_receive_continue + 0 (mach.development.t1 + 12) [0x3]\n"
        "    2    MyHotFunction + 0 (demo + 16) [0x4]\n"
    )
    assert is_idle_thread(thread) is False


# ----------------------------------------------------------------------
# filter_idle_threads: the toggles
# ----------------------------------------------------------------------


def test_skip_idle_false_keeps_every_thread(abm_helper):
    kept, stats = filter_idle_threads(abm_helper, skip_idle=False)
    assert len(kept) == len(abm_helper.threads) == 3
    assert stats.dropped_idle == 0


def test_skip_idle_default_is_on(abm_helper):
    """The default argument must filter — a caller that forgets the flag still
    gets the cost control."""
    kept, _ = filter_idle_threads(abm_helper)
    assert [t.label for t in kept] == ["com.apple.main-thread", "ABM.Encoder"]


def test_config_omitting_skip_idle_threads_still_filters(abm_helper):
    """Guards the `.get("skip_idle_threads", True)` default the plan mandates.

    Reading `config.get("skip_idle_threads")` would yield None → falsy → no
    filtering, silently flipping the default off for configs that never
    mention the key.
    """
    config = {"project_name": "demo"}  # no `skip_idle_threads` key at all
    kept, stats = filter_idle_threads(
        abm_helper,
        skip_idle=config.get("skip_idle_threads", True),
        min_samples=config.get("min_thread_samples", 1),
    )
    assert stats.dropped_idle == 1
    assert len(kept) == 2


def test_config_skip_idle_threads_false_disables_filtering(abm_helper):
    config = {"skip_idle_threads": False}
    kept, stats = filter_idle_threads(abm_helper, skip_idle=config.get("skip_idle_threads", True))
    assert stats.dropped_idle == 0
    assert len(kept) == 3


def test_min_samples_floor_is_independent_of_idle_filtering(abm_helper):
    """The encoder thread has 120 samples; a floor of 200 drops it even though
    it is plainly active."""
    kept, stats = filter_idle_threads(abm_helper, skip_idle=False, min_samples=200)
    assert stats.dropped_low_samples == 1
    assert [t.tid for t in kept] == ["0xcb3", "0xf73"]


def test_min_samples_and_idle_filter_compose(abm_helper):
    kept, stats = filter_idle_threads(abm_helper, skip_idle=True, min_samples=200)
    assert stats.dropped_low_samples == 1
    assert stats.dropped_idle == 1
    assert [t.tid for t in kept] == ["0xcb3"]


def test_drop_counts_are_logged_per_process(abm_helper, caplog):
    """Reduced coverage must never be silent."""
    with caplog.at_level(logging.INFO):
        filter_idle_threads(abm_helper)
    messages = [r.message for r in caplog.records]
    assert any("abm-helper [208]" in m and "idle" in m for m in messages)


def test_stats_summary_mentions_both_drop_reasons():
    stats = IdleFilterStats(total=10, kept=6, dropped_idle=3, dropped_low_samples=1)
    summary = stats.summary()
    assert "kept 6/10" in summary
    assert "3 idle" in summary
    assert "1 below sample floor" in summary


# ----------------------------------------------------------------------
# Behavior against the real file
# ----------------------------------------------------------------------


@requires_real_spindump
def test_real_spindump_drop_rate_is_substantial(real_report):
    """The filter exists to cut spend; assert it removes a meaningful share.

    Measured ~32% on `spindump.4.txt`. The band is wide because the exact rate
    is a property of the captured workload, not of the rule — the assertion
    guards against the rule silently degenerating to "drop nothing" or
    "drop everything".
    """
    threads = [t for p in real_report.processes for t in p.threads]
    idle = sum(1 for t in threads if is_idle_thread(t))
    ratio = idle / len(threads)
    assert 0.15 < ratio < 0.75, f"drop rate {ratio:.1%} is outside the expected band"


@requires_real_spindump
def test_real_spindump_never_drops_a_runnable_thread(real_report):
    """A thread with any on-CPU leaf must survive, whatever else it looks like."""
    for process in real_report.processes:
        for thread in process.threads:
            if any(f.is_runnable for f in thread.walk_frames() if not f.children):
                assert is_idle_thread(thread) is False
