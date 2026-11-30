"""Tests for `spindump_parser` — frame-tree reconstruction and process selection.

Covers the grammar facts the parser depends on, each verified against a real
spindump before being encoded here: 2-space indent per depth, a leading `*`
eating one indent column, the `???` / `(runnable)` / `<truncated>` frame
variants, `(suspended)` process headers, `Binary Images:` terminating the
frame region, and `select_processes` matching by name / identifier / path
basename.
"""

from __future__ import annotations

import logging

import pytest

from hindsight.core.spindump_util import (
    SpindumpFrame,
    parse_spindump,
    parse_spindump_text,
)
from hindsight.core.spindump_util.spindump_parser import _split_frame_body

from .conftest import FIXTURE_PATH, requires_real_spindump


# ----------------------------------------------------------------------
# File-level structure
# ----------------------------------------------------------------------


def test_parses_file_header_and_heavy_format(fixture_report):
    assert fixture_report.heavy_format is True
    assert fixture_report.header["OS Version"] == "Watch OS 27.2 (Build 24S53)"
    assert fixture_report.header["Duration"] == "9.99s"
    assert fixture_report.source_path.endswith("fixture_spindump.txt")


def test_parses_every_process(fixture_report):
    assert [p.name for p in fixture_report.processes] == ["abm-helper", "runningboardd"]


def test_process_header_fields(abm_helper):
    assert abm_helper.pid == 208
    assert abm_helper.identifier == "com.apple.abm.helper"
    assert abm_helper.path.endswith("/Support/abm-helper")
    assert abm_helper.num_samples == 500
    assert abm_helper.cpu_time_seconds == pytest.approx(0.012)
    assert abm_helper.suspended is False


def test_suspended_suffix_on_process_header(runningboardd):
    assert runningboardd.suspended is True
    assert runningboardd.pid == 92


def test_binary_images_map_binary_name_to_disk_path(abm_helper):
    assert (
        abm_helper.binary_images["ABMHelper"]
        == "/System/Library/PrivateFrameworks/ABMHelper.framework/ABMHelper"
    )
    assert abm_helper.binary_images["dyld"] == "/usr/lib/dyld"


def test_binary_images_terminates_the_frame_region(abm_helper):
    """No frame may be built out of a `Binary Images:` line."""
    for thread in abm_helper.threads:
        for frame in thread.walk_frames():
            assert "Binary Images" not in frame.raw
            assert not frame.raw.strip().startswith("0x")


# ----------------------------------------------------------------------
# Thread headers
# ----------------------------------------------------------------------


def test_thread_header_with_dispatch_queue(abm_helper):
    main = abm_helper.threads[0]
    assert main.tid == "0xcb3"
    assert main.dispatch_queue == "com.apple.main-thread"
    assert main.name is None
    assert main.samples == 500
    assert main.priority == 31
    assert main.last_ran_seconds_ago == pytest.approx(0.319)
    assert main.label == "com.apple.main-thread"


def test_thread_header_with_thread_name(abm_helper):
    runloop = abm_helper.threads[1]
    assert runloop.name == "ABM.Trace.RunLoop"
    assert runloop.dispatch_queue is None
    assert runloop.label == "ABM.Trace.RunLoop"
    assert runloop.cpu_time_seconds is None


def test_thread_header_cpu_time_parsed(abm_helper):
    encoder = abm_helper.threads[2]
    assert encoder.name == "ABM.Encoder"
    assert encoder.samples == 120
    assert encoder.cpu_time_seconds == pytest.approx(0.410)
    assert encoder.last_ran_seconds_ago is None


def test_cpu_time_with_less_than_marker_parsed():
    """`cpu time <0.001s (…)` must parse as 0.001, not be dropped."""
    report = parse_spindump_text(
        "Process:  demo [1]\n"
        "Num threads:      1\n"
        "\n"
        "  Thread 0x1    5 samples (1-5)    priority 4 (base 4)    "
        "cpu time <0.001s (1.0K cycles)\n"
        "  5  main + 0 (demo + 4) [0x1]\n"
    )
    assert report.processes[0].threads[0].cpu_time_seconds == pytest.approx(0.001)


# ----------------------------------------------------------------------
# Frame-tree depth reconstruction
# ----------------------------------------------------------------------


def test_frame_tree_depth_and_branching(abm_helper):
    """The main thread branches at `CFRunLoopRun` into 498 parked + 2 busy."""
    main = abm_helper.threads[0]
    assert len(main.root_frames) == 1

    start = main.root_frames[0]
    assert (start.symbol, start.binary, start.samples, start.depth) == (
        "start",
        "dyld",
        500,
        0,
    )

    unsymbolicated = start.children[0]
    assert unsymbolicated.symbol == "???"
    assert unsymbolicated.binary == "abm-helper"

    runloop = unsymbolicated.children[0]
    assert runloop.symbol == "CFRunLoopRun"
    # The branch point: two children with 498 and 2 samples.
    assert [c.samples for c in runloop.children] == [498, 2]
    assert [c.symbol for c in runloop.children] == [
        "__CFRunLoopRun",
        "__CFRUNLOOP_IS_SERVICING_THE_MAIN_DISPATCH_QUEUE__",
    ]


def test_kernel_star_frame_occupies_one_indent_column(abm_helper):
    """A `*`-marked kernel frame is a child of the line above it, not a sibling.

    This is the load-bearing indent rule: the `*` eats one of the two indent
    columns, so depth is `(whitespace + 1 - 2) // 2`.
    """
    main = abm_helper.threads[0]
    parked = main.root_frames[0].children[0].children[0].children[0]
    assert parked.symbol == "__CFRunLoopRun"

    service = parked.children[0]
    assert service.symbol == "__CFRunLoopServiceMachPort"

    kernel = service.children[0]
    assert kernel.symbol == "ipc_mqueue_receive_continue"
    assert kernel.is_kernel is True
    assert kernel.depth == service.depth + 1
    assert kernel.children == ()


def test_runnable_tail_captured(abm_helper):
    encoder = abm_helper.threads[2]
    leaves = {f.symbol: f for f in encoder.walk_frames() if not f.children}
    runnable = leaves["???"]
    assert runnable.tail == "(runnable)"
    assert runnable.is_runnable is True


def test_truncated_backtrace_marker_frame(abm_helper):
    encoder = abm_helper.threads[2]
    markers = [f for f in encoder.walk_frames() if f.symbol.startswith("<")]
    assert len(markers) == 1
    assert markers[0].symbol == "<patched truncated backtrace>"
    assert markers[0].binary == ""


def test_walk_and_leaves_agree(abm_helper):
    main = abm_helper.threads[0]
    all_frames = list(main.walk_frames())
    leaves = [f for f in all_frames if not f.children]
    assert len(all_frames) == 10
    assert {f.symbol for f in leaves} == {"ipc_mqueue_receive_continue", "ulock_wait"}


def test_branches_enumerates_every_root_to_leaf_path(abm_helper):
    main = abm_helper.threads[0]
    branches = list(main.branches())
    assert len(branches) == 2
    leaf_symbols = sorted(b[-1].symbol for b in branches)
    assert leaf_symbols == ["ipc_mqueue_receive_continue", "ulock_wait"]
    # Every branch starts at the same root.
    assert all(b[0].symbol == "start" for b in branches)


def test_deep_stacks_do_not_overflow_recursion():
    """Real spindumps reach 650+ frames deep; the tree ops must be iterative."""
    depth = 2000
    lines = ["Process:  deep [1]", "Num threads:      1", "", "  Thread 0x1    5 samples (1-5)    priority 4 (base 4)"]
    for i in range(depth):
        lines.append(f"{'  ' * (i + 1)}5  frame{i} + 0 (deep + {i}) [0x{i:x}]")
    report = parse_spindump_text("\n".join(lines) + "\n")

    thread = report.processes[0].threads[0]
    assert len(list(thread.walk_frames())) == depth
    branches = list(thread.branches())
    assert len(branches) == 1 and len(branches[0]) == depth


# ----------------------------------------------------------------------
# Frame body grammar
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "body,expected",
    [
        (
            "CFRunLoopRun + 64 (CoreFoundation + 908320) [0x19e730c20]",
            ("CFRunLoopRun", "CoreFoundation", "", None, None),
        ),
        (
            "??? (abm-helper + 4604) [0x1022511fc]",
            ("???", "abm-helper", "", None, None),
        ),
        (
            "objc_msgSend + 32 (libobjc.A.dylib + 8) [0x1a0] (runnable)",
            ("objc_msgSend", "libobjc.A.dylib", "(runnable)", None, None),
        ),
        (
            "_thread_entry + 4 (t8132.DEBUG.sharedcache + 12 exclave xnuproxyAddrSpace) [0xfb0]",
            ("_thread_entry", "t8132.DEBUG.sharedcache", "", None, None),
        ),
        ("<patched truncated backtrace>", ("<patched truncated backtrace>", "", "", None, None)),
        (
            "CFRunLoopRun (in CoreFoundation) + 64 (/Sources/CFRunLoop.c:3538) [0x19f7eeadc]",
            ("CFRunLoopRun", "CoreFoundation", "", "/Sources/CFRunLoop.c", 3538),
        ),
    ],
)
def test_split_frame_body_variants(body, expected):
    assert _split_frame_body(body) == expected


def test_symbolicated_grammar_keeps_source_paths():
    """A symbolicator-processed spindump carries real source paths; keep them."""
    report = parse_spindump_text(
        "Process:  demo [1]\n"
        "Num threads:      1\n"
        "\n"
        "  Thread 0x1    5 samples (1-5)    priority 4 (base 4)\n"
        "  5 main (in demo) + 8 (/repo/src/main.c:42) [0x100]\n"
        "    5 helper(int, char*) (in demo) + 4 (/repo/src/helper.cpp:7) [0x104]\n"
    )
    frames = list(report.processes[0].threads[0].walk_frames())
    assert frames[0].symbol == "main"
    assert (frames[0].source_file, frames[0].source_line) == ("/repo/src/main.c", 42)
    # Parens inside the symbol must not confuse the binary capture.
    assert frames[1].symbol == "helper(int, char*)"
    assert frames[1].binary == "demo"
    assert (frames[1].source_file, frames[1].source_line) == ("/repo/src/helper.cpp", 7)


def test_unclassifiable_line_is_skipped_not_raised(caplog):
    """A spindump variant from another OS build must degrade, not crash."""
    with caplog.at_level(logging.DEBUG):
        report = parse_spindump_text(
            "Process:  demo [1]\n"
            "Num threads:      1\n"
            "\n"
            "  Thread 0x1    5 samples (1-5)    priority 4 (base 4)\n"
            "  5  main + 0 (demo + 4) [0x1]\n"
            "    !!! this line matches no known frame grammar !!!\n"
            "    5  next + 0 (demo + 8) [0x2]\n"
        )
    frames = list(report.processes[0].threads[0].walk_frames())
    assert [f.symbol for f in frames] == ["main", "next"]


def test_empty_input_yields_empty_report():
    report = parse_spindump_text("")
    assert report.processes == ()
    assert report.heavy_format is False


def test_missing_heavy_format_banner_warns(caplog):
    with caplog.at_level(logging.WARNING):
        parse_spindump_text("Process:  demo [1]\nNum threads:      0\n")
    assert any("Heavy format" in r.message for r in caplog.records)


# ----------------------------------------------------------------------
# select_processes
# ----------------------------------------------------------------------


def test_select_processes_matches_by_name(fixture_report):
    selected = fixture_report.select_processes(["abm-helper"])
    assert [p.name for p in selected] == ["abm-helper"]


def test_select_processes_matches_by_identifier(fixture_report):
    selected = fixture_report.select_processes(["com.apple.abm.helper"])
    assert [p.name for p in selected] == ["abm-helper"]


def test_select_processes_matches_by_path_basename(fixture_report):
    """`/usr/libexec/runningboardd` is reachable by its path basename."""
    selected = fixture_report.select_processes(["runningboardd"])
    assert [p.pid for p in selected] == [92]


def test_select_processes_is_case_insensitive(fixture_report):
    selected = fixture_report.select_processes(["ABM-HELPER", "COM.APPLE.ABM.HELPER"])
    # Both names resolve to the same process — returned once, not twice.
    assert [p.name for p in selected] == ["abm-helper"]


def test_select_processes_unknown_name_warns_and_yields_nothing(fixture_report, caplog):
    with caplog.at_level(logging.WARNING):
        selected = fixture_report.select_processes(["abm-helpr"])
    assert selected == []
    warnings = [r.message for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("abm-helpr" in m for m in warnings)
    # The typo is close enough that the closest-match hint should fire.
    assert any("abm-helper" in m for m in warnings)


def test_select_processes_empty_list_selects_nothing(fixture_report):
    assert fixture_report.select_processes([]) == []
    assert fixture_report.select_processes(["", "   "]) == []


def test_select_processes_mixed_known_and_unknown(fixture_report):
    selected = fixture_report.select_processes(["abm-helper", "does-not-exist"])
    assert [p.name for p in selected] == ["abm-helper"]


# ----------------------------------------------------------------------
# Regression guards against the real file
# ----------------------------------------------------------------------


@requires_real_spindump
def test_real_spindump_parses_every_thread(real_report):
    """Thread count must match a plain grep of `^  Thread 0x` in the file."""
    from .conftest import REAL_SPINDUMP_PATH

    text = REAL_SPINDUMP_PATH.read_text(encoding="utf-8", errors="replace")
    expected = sum(1 for line in text.split("\n") if line.startswith("  Thread 0x"))
    actual = sum(len(p.threads) for p in real_report.processes)
    assert actual == expected


@requires_real_spindump
def test_real_spindump_has_no_odd_parity_indentation(real_report):
    """0 odd-parity frames out of 15243 was the measured premise for the
    2-spaces-per-depth rule; a violation means the grammar has drifted."""
    for process in real_report.processes:
        for thread in process.threads:
            for root in thread.root_frames:
                assert root.depth == 0
