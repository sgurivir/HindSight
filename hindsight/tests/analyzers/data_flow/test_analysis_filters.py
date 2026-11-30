"""Tests for analysis_filters.py — merging the config and CLI filters, node filtering, recorded filters."""

from hindsight.analyzers.data_flow.analysis_filters import (
    AnalysisFilters,
    filters_changed,
    save_filters,
    should_analyze_node,
)


def _node(*paths):
    return {"function": "f", "location": [{"file_path": p} for p in paths]}


def test_config_and_cli_filters_are_merged_sorted_and_deduplicated():
    filters = AnalysisFilters.from_config_and_args(
        {"include_directories": ["b", "a"], "exclude_directories": ["Tests"], "exclude_files": None},
        include_directories=["a", "c"], exclude_directories=None, exclude_files=["Gen.swift"],
    )

    assert filters == AnalysisFilters(["a", "b", "c"], ["Tests"], ["Gen.swift"])


def test_include_directories_limit_the_analyzed_functions():
    config = {"include_directories": ["apps/StudyApp"]}

    assert should_analyze_node(_node("apps/StudyApp/AppDelegate.m"), config)
    assert not should_analyze_node(_node("apps/PPGReader/AppDelegate.m"), config)
    # A node passes if any of its locations passes.
    assert should_analyze_node(_node("apps/PPGReader/X.m", "./apps/StudyApp/X.m"), config)


def test_exclude_directories_and_files():
    config = {"exclude_directories": ["Tests"], "exclude_files": ["Generated.swift"]}

    assert not should_analyze_node(_node("App/Tests/FooTests.m"), config)
    assert not should_analyze_node(_node("App/Model/Generated.swift"), config)
    assert should_analyze_node(_node("App/Model/Cart.swift"), config)


def test_nodes_without_location_or_filters_pass():
    assert should_analyze_node({"function": "f"}, {"include_directories": ["src"]})
    assert should_analyze_node(_node("anything/x.m"), {})


def test_recorded_filters_detect_a_change(tmp_path):
    filters = AnalysisFilters(["src"], ["Tests"], [])

    assert filters_changed(str(tmp_path), filters)  # nothing recorded yet
    save_filters(str(tmp_path), filters)
    assert not filters_changed(str(tmp_path), filters)
    assert filters_changed(str(tmp_path), AnalysisFilters(["src"], [], []))
