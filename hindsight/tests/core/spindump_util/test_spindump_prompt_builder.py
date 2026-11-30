"""Tests for `SpindumpPromptBuilder` — prompt rendering, cache key, grep seeds.

The signature test is the load-bearing one: `thread_signature` is the
`AnalyzedRecordsRegistry` cache key, so it must be stable across the fields
that differ between two spindumps of the same workload (addresses,
`last ran Ns ago`, sample counts) while still distinguishing genuinely
different stacks.
"""

from __future__ import annotations

import pytest

from hindsight.core.spindump_util import SpindumpPromptBuilder, parse_spindump_text
from hindsight.core.spindump_util.spindump_prompt_builder import MAX_RENDER_DEPTH


def _process_and_thread(frame_lines: str, *, header: str = "500 samples (1-500)    priority 4 (base 4)"):
    report = parse_spindump_text(
        "Process:  demo [7]\n"
        "Path:             /usr/libexec/demo\n"
        "Identifier:       com.example.demo\n"
        "Num samples:      500 (1-500)\n"
        "Num threads:      1\n"
        "\n"
        f"  Thread 0x1    {header}\n"
        f"{frame_lines}"
    )
    process = report.processes[0]
    return process, process.threads[0]


# ----------------------------------------------------------------------
# build_thread_prompt
# ----------------------------------------------------------------------


def test_prompt_includes_process_and_thread_facts(abm_helper):
    prompt = SpindumpPromptBuilder.build_thread_prompt(abm_helper, abm_helper.threads[0])
    assert "- Name: abm-helper" in prompt
    assert "- PID: 208" in prompt
    assert "- Bundle identifier: com.apple.abm.helper" in prompt
    assert "- Thread id: 0xcb3" in prompt
    assert "- Dispatch queue: com.apple.main-thread" in prompt
    assert "- Samples in this thread: 500" in prompt
    assert "- Priority: 31" in prompt


def test_prompt_marks_a_suspended_process(runningboardd):
    prompt = SpindumpPromptBuilder.build_thread_prompt(runningboardd, runningboardd.threads[0])
    assert "- State: suspended at sample time" in prompt


def test_prompt_preserves_branch_structure_and_sample_counts(abm_helper):
    """Sample counts and indentation are how the model picks the hot subtree."""
    prompt = SpindumpPromptBuilder.build_thread_prompt(abm_helper, abm_helper.threads[0])
    tree = prompt.split("```")[1]
    lines = [line for line in tree.split("\n") if line.strip()]

    assert lines[0] == "500  start (dyld)"
    assert lines[1] == "  500  ??? (abm-helper)"
    assert lines[2] == "    500  CFRunLoopRun (CoreFoundation)"
    # The branch: two children at the same indent, 498 and 2 samples.
    assert lines[3] == "      498  __CFRunLoopRun (CoreFoundation)"
    servicing = next(l for l in lines if "SERVICING" in l)
    assert servicing.startswith("      2  ")
    assert servicing.index("2") == lines[3].index("4")


def test_prompt_marks_kernel_frames_with_a_star(abm_helper):
    prompt = SpindumpPromptBuilder.build_thread_prompt(abm_helper, abm_helper.threads[0])
    assert "*498  ipc_mqueue_receive_continue (mach.development.t8150)" in prompt


def test_prompt_carries_the_runnable_marker(abm_helper):
    prompt = SpindumpPromptBuilder.build_thread_prompt(abm_helper, abm_helper.threads[2])
    assert "??? (ABMHelper) (runnable)" in prompt


def test_prompt_explains_the_notation(abm_helper):
    prompt = SpindumpPromptBuilder.build_thread_prompt(abm_helper, abm_helper.threads[0])
    assert "`<samples>  <symbol> (<binary>)`" in prompt
    assert "leading `*` marks a kernel" in prompt


def test_prompt_truncates_absurdly_deep_trees():
    lines = "".join(
        f"{'  ' * (i + 1)}5  frame{i} + 0 (demo + {i}) [0x{i:x}]\n"
        for i in range(MAX_RENDER_DEPTH + 20)
    )
    process, thread = _process_and_thread(lines)
    prompt = SpindumpPromptBuilder.build_thread_prompt(process, thread)
    assert "… (deeper frames omitted)" in prompt
    assert f"frame{MAX_RENDER_DEPTH + 19}" not in prompt


# ----------------------------------------------------------------------
# thread_signature — the cache key
# ----------------------------------------------------------------------


def test_signature_is_one_frame_per_line(abm_helper):
    signature = SpindumpPromptBuilder.thread_signature(abm_helper, abm_helper.threads[1])
    assert signature.split("\n") == [
        "abm-helper [208] thread 0xf73",
        "_pthread_start (libsystem_pthread.dylib)",
        "  ABMTraceRunLoopMain (ABMHelper)",
        "    __CFRunLoopRun (CoreFoundation)",
        "      __CFRunLoopServiceMachPort (CoreFoundation)",
        "        ipc_mqueue_receive_continue (mach.development.t8150)",
    ]


def test_signature_is_stable_across_volatile_fields():
    """Addresses, `last ran`, and sample counts all differ between two dumps of
    the same workload; the cache must still hit."""
    frames_a = (
        "  500  main + 0 (demo + 4) [0x1000]\n"
        "    500  work + 0 (demo + 8) [0x1004]\n"
    )
    frames_b = (
        "  312  main + 96 (demo + 4) [0xdeadbeef]\n"
        "    311  work + 12 (demo + 8) [0xfeedface]\n"
    )
    pa, ta = _process_and_thread(
        frames_a, header="500 samples (1-500)    priority 4 (base 4)    last ran 0.319s ago"
    )
    pb, tb = _process_and_thread(
        frames_b, header="312 samples (1-312)    priority 4 (base 4)    last ran 91.7s ago"
    )
    assert SpindumpPromptBuilder.thread_signature(pa, ta) == SpindumpPromptBuilder.thread_signature(pb, tb)


def test_signature_distinguishes_different_stacks():
    pa, ta = _process_and_thread("  500  main + 0 (demo + 4) [0x1]\n")
    pb, tb = _process_and_thread("  500  other + 0 (demo + 4) [0x1]\n")
    assert SpindumpPromptBuilder.thread_signature(pa, ta) != SpindumpPromptBuilder.thread_signature(pb, tb)


def test_signature_distinguishes_branch_shape():
    """Same frames, different nesting → different signature."""
    nested, t_nested = _process_and_thread(
        "  500  a + 0 (demo + 4) [0x1]\n"
        "    500  b + 0 (demo + 8) [0x2]\n"
        "      500  c + 0 (demo + 12) [0x3]\n"
    )
    branched, t_branched = _process_and_thread(
        "  500  a + 0 (demo + 4) [0x1]\n"
        "    250  b + 0 (demo + 8) [0x2]\n"
        "    250  c + 0 (demo + 12) [0x3]\n"
    )
    assert SpindumpPromptBuilder.thread_signature(nested, t_nested) != SpindumpPromptBuilder.thread_signature(
        branched, t_branched
    )


def test_signature_includes_process_and_thread_identity(abm_helper):
    signature = SpindumpPromptBuilder.thread_signature(abm_helper, abm_helper.threads[0])
    assert signature.startswith("abm-helper [208] thread 0xcb3")


# ----------------------------------------------------------------------
# extract_symbol_hints — grep seeds
# ----------------------------------------------------------------------


def test_symbol_hints_exclude_system_binaries(abm_helper):
    """Grepping the repo for `CFRunLoopRun` wastes a tool call."""
    hints = SpindumpPromptBuilder.extract_symbol_hints(abm_helper.threads[0])
    assert hints == ("abm::HelperServerInternal::isBusy()",)


def test_symbol_hints_exclude_kernel_frames_and_unsymbolicated(abm_helper):
    hints = SpindumpPromptBuilder.extract_symbol_hints(abm_helper.threads[2])
    assert "???" not in hints
    assert not any("ipc_mqueue" in h for h in hints)
    assert hints == ("-[ABMSampleEncoder _encodeLoop]", "ABMSampleStoreAppend")


def test_symbol_hints_are_deduplicated_in_first_seen_order():
    process, thread = _process_and_thread(
        "  500  alpha + 0 (demo + 4) [0x1]\n"
        "    500  beta + 0 (demo + 8) [0x2]\n"
        "      500  alpha + 0 (demo + 12) [0x3]\n"
    )
    assert SpindumpPromptBuilder.extract_symbol_hints(thread) == ("alpha", "beta")


def test_symbol_hints_respect_the_limit():
    lines = "".join(
        f"{'  ' * (i + 1)}5  sym{i} + 0 (demo + {i}) [0x{i:x}]\n" for i in range(50)
    )
    _, thread = _process_and_thread(lines)
    assert len(SpindumpPromptBuilder.extract_symbol_hints(thread, limit=5)) == 5


def test_symbol_hints_empty_for_an_all_system_thread():
    _, thread = _process_and_thread(
        "  500  CFRunLoopRun + 0 (CoreFoundation + 4) [0x1]\n"
        "    500  mach_msg + 0 (libsystem_kernel.dylib + 8) [0x2]\n"
    )
    assert SpindumpPromptBuilder.extract_symbol_hints(thread) == ()


# ----------------------------------------------------------------------
# thread_display_data — the report payload
# ----------------------------------------------------------------------


def test_display_data_carries_the_fields_the_report_needs(abm_helper):
    data = SpindumpPromptBuilder.thread_display_data(abm_helper, abm_helper.threads[0])
    assert data["process_name"] == "abm-helper"
    assert data["pid"] == 208
    assert data["thread_id"] == "0xcb3"
    assert data["thread_label"] == "com.apple.main-thread"
    assert data["sample_count"] == 500
    assert data["identifier"] == "com.apple.abm.helper"


def test_display_data_frames_are_json_serializable(abm_helper):
    import json

    data = SpindumpPromptBuilder.thread_display_data(abm_helper, abm_helper.threads[0])
    round_tripped = json.loads(json.dumps(data))
    assert round_tripped["frames"][0]["symbol"] == "start"
    assert round_tripped["frames"][0]["children"][0]["symbol"] == "???"


def test_display_data_preserves_the_whole_tree(abm_helper):
    data = SpindumpPromptBuilder.thread_display_data(abm_helper, abm_helper.threads[0])

    def count(node):
        return 1 + sum(count(c) for c in node["children"])

    total = sum(count(root) for root in data["frames"])
    assert total == len(list(abm_helper.threads[0].walk_frames()))


def test_display_data_handles_deep_trees():
    """Serialization must be iterative for the same reason the parser is."""
    lines = "".join(
        f"{'  ' * (i + 1)}5  frame{i} + 0 (demo + {i}) [0x{i:x}]\n" for i in range(2000)
    )
    process, thread = _process_and_thread(lines)
    data = SpindumpPromptBuilder.thread_display_data(process, thread)
    node = data["frames"][0]
    depth = 1
    while node["children"]:
        node = node["children"][0]
        depth += 1
    assert depth == 2000


# ----------------------------------------------------------------------
# frame_identities — knowledge-store hydration
# ----------------------------------------------------------------------


def test_frame_identities_shaped_for_prior_knowledge_lookup(abm_helper):
    identities = SpindumpPromptBuilder.frame_identities(abm_helper.threads[2])
    assert identities == [
        ("-[ABMSampleEncoder _encodeLoop]", None, None),
        ("ABMSampleStoreAppend", None, None),
    ]
