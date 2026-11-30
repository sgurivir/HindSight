"""Tests for `frame_file_resolver` — deterministic frame → repo-file narrowing.

The regression guard that motivates this whole module is
`test_spindump_frames_contain_no_filenames`: `trace_analyzer`'s
`FileNameExtractorFromTrace` scrapes *literal filename tokens* out of trace
text, and a spindump has none — measured at 0 of 23846 frames. That is why
this resolver extracts type names from symbols and looks them up in the file
index instead of asking an LLM to find filenames that aren't there.
"""

from __future__ import annotations

import re

import pytest

from hindsight.core.spindump_util import (
    FrameFileResolver,
    FrameResolution,
    extract_identifiers,
    is_system_binary,
    parse_spindump_text,
)
from hindsight.core.spindump_util.frame_file_resolver import IDENTIFIER_STOP_LIST

from .conftest import requires_real_spindump


class FakeIndex:
    """Stands in for `FileContentProvider` — only `all_candidates_for` is used."""

    def __init__(self, mapping=None):
        self._mapping = {k.lower(): list(v) for k, v in (mapping or {}).items()}
        self.queries = []

    def all_candidates_for(self, filename):
        self.queries.append(filename)
        return list(self._mapping.get(filename.lower(), []))


def _thread(frame_lines: str):
    report = parse_spindump_text(
        "Process:  demo [1]\n"
        "Num threads:      1\n"
        "\n"
        "  Thread 0x1    500 samples (1-500)    priority 4 (base 4)\n"
        f"{frame_lines}"
    )
    return report.processes[0].threads[0]


# ----------------------------------------------------------------------
# System-binary classification
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "binary",
    [
        "libsystem_kernel.dylib",
        "libsystem_pthread.dylib",
        "libdispatch.dylib",
        "libobjc.A.dylib",
        "dyld",
        "CoreFoundation",
        "Foundation",
        "IOKit",
        "mach.development.t8320",
        "com.apple.CoreFoundation",
        "",
    ],
)
def test_system_binaries_recognized(binary):
    assert is_system_binary(binary) is True


@pytest.mark.parametrize("binary", ["ABMHelper", "abm-helper", "MyProduct", "locationd"])
def test_product_binaries_not_system(binary):
    assert is_system_binary(binary) is False


def test_system_and_kernel_frames_are_dropped():
    thread = _thread(
        "  500  MyProductEntry + 0 (MyProduct + 4) [0x1]\n"
        "    500  CFRunLoopRun + 0 (CoreFoundation + 8) [0x2]\n"
        "      500  mach_msg + 0 (libsystem_kernel.dylib + 12) [0x3]\n"
        "       *500  ipc_mqueue_receive_continue + 0 (mach.development.t1 + 16) [0x4]\n"
    )
    resolution = FrameFileResolver("/repo", FakeIndex()).resolve_thread(thread)
    assert resolution.system_frame_count == 3
    assert resolution.product_frame_count == 1
    assert resolution.unresolved_identifiers == ("MyProductEntry",)


def test_kernel_frame_in_a_product_binary_is_still_dropped():
    """The `*` marker alone is disqualifying, whatever binary is named."""
    thread = _thread("  *500  SomeKextEntry + 0 (MyProduct + 4) [0x1]\n")
    resolution = FrameFileResolver("/repo", FakeIndex()).resolve_thread(thread)
    assert resolution.product_frame_count == 0
    assert resolution.system_frame_count == 1


# ----------------------------------------------------------------------
# Identifier extraction
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "symbol,expected",
    [
        # Objective-C instance / class methods → the class name.
        ("-[AXEventProcessor _runHIDEventReceiveThread]", ("AXEventProcessor",)),
        ("+[NSString stringWithFormat:]", ("NSString",)),
        ("-[NSRunLoop(NSRunLoop) runMode:beforeDate:]", ("NSRunLoop",)),
        # C++ qualified names → class first, then the enclosing namespace.
        ("abm::HelperServerInternal::isBusy()", ("HelperServerInternal", "abm")),
        ("CA::Render::Updater::update(int)", ("Updater", "Render")),
        # Plain C symbols → the whole symbol, as a grep seed.
        ("SASampleStoreAppend", ("SASampleStoreAppend",)),
        ("_pthread_start", ("_pthread_start",)),
        # Nothing extractable.
        ("???", ()),
        ("", ()),
        ("<patched truncated backtrace>", ()),
    ],
)
def test_extract_identifiers(symbol, expected):
    assert extract_identifiers(symbol) == expected


def test_cxx_template_arguments_stripped():
    assert extract_identifiers("std::vector<int>::push_back(int)") == ("vector",)


def test_destructor_tilde_stripped():
    assert "HelperServer" in extract_identifiers("abm::HelperServer::~HelperServer()")


@pytest.mark.parametrize("noise", ["CA", "std", "swift", "AG", "AGX", "os", "cold"])
def test_stop_list_rejects_noise_identifiers(noise):
    """The census showed `CA` alone spanning 708 frames; without the stop-list
    the top lookups are all garbage."""
    assert noise.lower() in IDENTIFIER_STOP_LIST
    assert extract_identifiers(f"{noise}::doThing()") == ()


@pytest.mark.parametrize("real", ["HelperServerInternal", "SASampleStore", "RBSXPCMessage"])
def test_stop_list_retains_real_identifiers(real):
    assert extract_identifiers(f"ns::{real}::method()")[0] == real


def test_short_identifiers_rejected():
    """Two-letter prefixes are noise even when not explicitly stop-listed."""
    assert extract_identifiers("Qz::doThing()") == ()


def test_swift_mangled_symbol_without_toolchain_is_skipped(monkeypatch):
    monkeypatch.setattr(
        "hindsight.core.spindump_util.frame_file_resolver._SWIFT_DEMANGLE_AVAILABLE",
        False,
    )
    assert extract_identifiers("$s3Foo3BarV4bazyyF") == ()


# ----------------------------------------------------------------------
# Index lookup
# ----------------------------------------------------------------------


def test_index_hit_produces_a_repo_relative_path():
    index = FakeIndex({"HelperServerInternal.mm": ["/repo/Sources/HelperServerInternal.mm"]})
    thread = _thread("  500  abm::HelperServerInternal::isBusy() + 0 (ABMHelper + 4) [0x1]\n")

    resolution = FrameFileResolver("/repo", index).resolve_thread(thread)
    assert resolution.resolved_files == ("Sources/HelperServerInternal.mm",)
    assert resolution.unresolved_identifiers == ("abm",)


def test_index_miss_lands_in_unresolved_identifiers():
    thread = _thread("  500  -[AXEventProcessor run] + 0 (Accessibility + 4) [0x1]\n")
    resolution = FrameFileResolver("/repo", FakeIndex()).resolve_thread(thread)
    assert resolution.resolved_files == ()
    assert resolution.unresolved_identifiers == ("AXEventProcessor",)


def test_every_candidate_extension_is_tried():
    index = FakeIndex()
    thread = _thread("  500  MyClassDoThing + 0 (MyProduct + 4) [0x1]\n")
    FrameFileResolver("/repo", index).resolve_thread(thread)
    assert set(index.queries) == {
        "MyClassDoThing.m",
        "MyClassDoThing.mm",
        "MyClassDoThing.swift",
        "MyClassDoThing.cpp",
        "MyClassDoThing.cc",
        "MyClassDoThing.c",
        "MyClassDoThing.h",
        "MyClassDoThing.hpp",
    }


def test_hit_outside_the_repo_stays_absolute():
    """A `../../` walk isn't resolvable by the LLM's read tools."""
    index = FakeIndex({"Widget.swift": ["/elsewhere/Widget.swift"]})
    thread = _thread("  500  -[Widget draw] + 0 (MyProduct + 4) [0x1]\n")
    resolution = FrameFileResolver("/repo", index).resolve_thread(thread)
    assert resolution.resolved_files == ("/elsewhere/Widget.swift",)


def test_duplicate_identifiers_resolved_once():
    index = FakeIndex({"Widget.swift": ["/repo/Widget.swift"]})
    thread = _thread(
        "  500  -[Widget draw] + 0 (MyProduct + 4) [0x1]\n"
        "    500  -[Widget layout] + 0 (MyProduct + 8) [0x2]\n"
        "      500  -[Widget draw] + 0 (MyProduct + 12) [0x3]\n"
    )
    resolution = FrameFileResolver("/repo", index).resolve_thread(thread)
    assert resolution.resolved_files == ("Widget.swift",)
    assert index.queries.count("Widget.swift") == 1


def test_missing_provider_still_yields_grep_seeds():
    """Without an index the resolver degrades to identifier extraction only."""
    thread = _thread("  500  -[Widget draw] + 0 (MyProduct + 4) [0x1]\n")
    resolution = FrameFileResolver("/repo", None).resolve_thread(thread)
    assert resolution.resolved_files == ()
    assert resolution.unresolved_identifiers == ("Widget",)


def test_index_lookup_failure_does_not_crash_the_run():
    class ExplodingIndex:
        def all_candidates_for(self, filename):
            raise RuntimeError("index corrupt")

    thread = _thread("  500  -[Widget draw] + 0 (MyProduct + 4) [0x1]\n")
    resolution = FrameFileResolver("/repo", ExplodingIndex()).resolve_thread(thread)
    assert resolution.unresolved_identifiers == ("Widget",)


# ----------------------------------------------------------------------
# require_repo_files policy
# ----------------------------------------------------------------------


def test_thread_with_no_overlap_reports_no_repo_overlap():
    """All-system thread → skipped before any LLM call under `require_repo_files`."""
    thread = _thread(
        "  500  CFRunLoopRun + 0 (CoreFoundation + 4) [0x1]\n"
        "    500  mach_msg + 0 (libsystem_kernel.dylib + 8) [0x2]\n"
    )
    resolution = FrameFileResolver("/repo", FakeIndex()).resolve_thread(thread)
    assert resolution.has_repo_overlap is False


def test_thread_with_only_grep_seeds_has_overlap():
    """`require_repo_files` keeps threads whose symbols are worth grepping even
    when the index resolved nothing — the repo may build a differently-named
    binary."""
    thread = _thread("  500  -[Widget draw] + 0 (MyProduct + 4) [0x1]\n")
    resolution = FrameFileResolver("/repo", FakeIndex()).resolve_thread(thread)
    assert resolution.resolved_files == ()
    assert resolution.has_repo_overlap is True


def test_empty_resolution_has_no_overlap():
    assert FrameResolution().has_repo_overlap is False


# ----------------------------------------------------------------------
# The measured premise
# ----------------------------------------------------------------------


@requires_real_spindump
def test_spindump_frames_contain_no_filenames(real_report):
    """Regression guard for the 0-filenames finding.

    `FileNameExtractorFromTrace` works by scraping literal filename tokens out
    of trace text. A raw spindump has none — every frame is
    `symbol + offset (Binary + offset) [address]` — so that extractor returns
    `[]` for every thread and cannot be reused here. If this ever fails, the
    input format has changed and the resolver's whole premise needs revisiting.
    """
    token = re.compile(r"\b[\w.-]+\.(?:c|cc|cpp|m|mm|swift|h|hpp)\b")
    offenders = [
        frame.raw
        for process in real_report.processes
        for thread in process.threads
        for frame in thread.walk_frames()
        if token.search(frame.raw)
    ]
    assert offenders == []


@requires_real_spindump
def test_real_spindump_most_frames_are_system_frames(real_report):
    """~76%+ of frames can never map to the repo. The resolver drops them up
    front; this asserts the reduction is real and not a rounding artifact."""
    frames = [f for p in real_report.processes for t in p.threads for f in t.walk_frames()]
    droppable = sum(1 for f in frames if f.is_kernel or is_system_binary(f.binary))
    assert droppable / len(frames) > 0.7


@requires_real_spindump
def test_real_spindump_product_frames_mostly_yield_identifiers(real_report):
    """Of the frames that survive the system filter, most must produce a usable
    identifier — otherwise the resolver hands the LLM nothing to work with."""
    product = [
        f
        for p in real_report.processes
        for t in p.threads
        for f in t.walk_frames()
        if f.is_symbolicated and not f.is_kernel and not is_system_binary(f.binary)
    ]
    assert product, "expected some non-system symbolicated frames"
    with_identifier = sum(1 for f in product if extract_identifiers(f.symbol))
    assert with_identifier / len(product) > 0.5
