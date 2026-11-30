"""Tests for `SpindumpAnalysysResultsLocalFSSubscriber`.

Two behaviors distinguish it from the trace subscriber it inherits from:
results land under `results/spindump_analysis/`, and files are named after the
`spindump_id`. The `ANALYSIS_SUBDIR` promotion must leave trace behavior
untouched — that is asserted here too, since the refactor touched shared code.
"""

from __future__ import annotations

import json
import os

import pytest

from hindsight.results_store.spindump_analysys_results_local_fs_subscriber import (
    SpindumpAnalysysResultsLocalFSSubscriber,
)
from hindsight.results_store.trace_analysys_results_local_fs_subscriber import (
    TraceAnalysysResultsLocalFSSubscriber,
)


def _result(**overrides):
    base = {
        "spindump_id": "spindump_abm-helper_0xcb3",
        "trace_id": "spindump_abm-helper_0xcb3",
        "callstack": ["abm-helper [208] thread 0xcb3", "start"],
        "results": [{"issue": "main thread stalls", "severity": "critical"}],
        "repo_name": "demo",
    }
    base.update(overrides)
    return base


# ----------------------------------------------------------------------
# Directory + filename
# ----------------------------------------------------------------------


def test_results_land_in_the_spindump_analysis_directory(tmp_path):
    sub = SpindumpAnalysysResultsLocalFSSubscriber(str(tmp_path))
    sub.set_repo_name("demo")
    assert sub.get_analysis_dir("demo") == os.path.join(
        str(tmp_path), "demo", "results", "spindump_analysis"
    )


def test_trace_subclass_still_writes_to_trace_analysis(tmp_path):
    """The `ANALYSIS_SUBDIR` promotion must be behavior-neutral for traces."""
    sub = TraceAnalysysResultsLocalFSSubscriber(str(tmp_path))
    sub.set_repo_name("demo")
    assert sub.get_analysis_dir("demo") == os.path.join(
        str(tmp_path), "demo", "results", "trace_analysis"
    )
    assert TraceAnalysysResultsLocalFSSubscriber.ANALYSIS_SUBDIR == "trace_analysis"


def test_filename_is_keyed_on_the_spindump_id(tmp_path):
    sub = SpindumpAnalysysResultsLocalFSSubscriber(str(tmp_path))
    assert (
        sub._generate_filename(_result())
        == "spindump_abm-helper_0xcb3_analysis.json"
    )


def test_filename_strips_unsafe_characters(tmp_path):
    sub = SpindumpAnalysysResultsLocalFSSubscriber(str(tmp_path))
    name = sub._generate_filename(_result(spindump_id="spindump_a/b:c_0x1"))
    assert "/" not in name and ":" not in name
    assert name.endswith("_analysis.json")


def test_filename_falls_back_when_no_spindump_id(tmp_path):
    """A result written without an id must still land somewhere sensible."""
    sub = SpindumpAnalysysResultsLocalFSSubscriber(str(tmp_path))
    name = sub._generate_filename(_result(spindump_id="", trace_id="trace_0001"))
    assert name == "trace_trace_0001_analysis.json"


# ----------------------------------------------------------------------
# Round trip
# ----------------------------------------------------------------------


def test_result_is_written_and_reloaded(tmp_path):
    sub = SpindumpAnalysysResultsLocalFSSubscriber(str(tmp_path))
    sub.set_repo_name("demo")
    sub.on_result_added("rid", _result())

    written = os.path.join(
        str(tmp_path),
        "demo",
        "results",
        "spindump_analysis",
        "spindump_abm-helper_0xcb3_analysis.json",
    )
    assert os.path.exists(written)
    with open(written, encoding="utf-8") as f:
        assert json.load(f)["spindump_id"] == "spindump_abm-helper_0xcb3"


def test_load_existing_results_rehydrates_the_publisher(tmp_path):
    """`trace_id` is set to the `spindump_id` by the runner, so the inherited
    loader re-hydrates the publisher's cache with no override."""

    class FakePublisher:
        def __init__(self):
            self.added = []

        def add_trace_result(self, repo_name, trace_id, callstack, result):
            self.added.append((repo_name, trace_id, tuple(callstack)))

        def publish_result(self, repo_name, result):
            self.added.append((repo_name, None, ()))

    sub = SpindumpAnalysysResultsLocalFSSubscriber(str(tmp_path))
    sub.set_repo_name("demo")
    sub.on_result_added("rid", _result())

    publisher = FakePublisher()
    loaded = sub.load_existing_results("demo", publisher)

    assert loaded == 1
    assert publisher.added[0][1] == "spindump_abm-helper_0xcb3"


def test_spindump_and_trace_results_do_not_collide(tmp_path):
    """Both analyzers can run against the same repo without overwriting."""
    spindump = SpindumpAnalysysResultsLocalFSSubscriber(str(tmp_path))
    spindump.set_repo_name("demo")
    trace = TraceAnalysysResultsLocalFSSubscriber(str(tmp_path))
    trace.set_repo_name("demo")

    spindump.on_result_added("a", _result())
    trace.on_result_added("b", {"trace_id": "trace_0001", "callstack": ["x"], "results": []})

    spindump_dir = os.path.join(str(tmp_path), "demo", "results", "spindump_analysis")
    trace_dir = os.path.join(str(tmp_path), "demo", "results", "trace_analysis")
    assert os.listdir(spindump_dir) == ["spindump_abm-helper_0xcb3_analysis.json"]
    assert os.listdir(trace_dir) == ["trace_trace_0001_analysis.json"]
