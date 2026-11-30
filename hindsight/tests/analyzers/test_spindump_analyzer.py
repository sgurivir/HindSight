"""Tests for `SpindumpAnalysisRunner` work-item construction and CLI wiring.

The runner's LLM path is covered by `test_pipeline_spindump.py`; what is tested
here is everything that happens *before* the pipeline runs — the four cheap
pre-filters that decide which threads cost money:

  1. `processes` selects the right threads (and `--processes` overrides it)
  2. the idle filter defaults to on, including when the config omits the key
  3. `require_repo_files` skips threads with no repo overlap
  4. the registry pre-check skips threads analyzed in a prior run
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hindsight.analyzers.spindump_analyzer import (
    SpindumpAnalysisRunner,
    build_arg_parser,
)

FIXTURE_SPINDUMP = str(
    Path(__file__).parent.parent / "core" / "spindump_util" / "fixture_spindump.txt"
)


class FakeIndex:
    """Stands in for `FileContentProvider`; only `all_candidates_for` is used."""

    def __init__(self, mapping=None):
        self._mapping = {k.lower(): list(v) for k, v in (mapping or {}).items()}

    def all_candidates_for(self, filename):
        return list(self._mapping.get(filename.lower(), []))


@pytest.fixture
def runner(tmp_path, monkeypatch):
    """A runner wired to the fixture spindump with all I/O stubbed out.

    Knowledge-store seeding and the file-content provider are the only external
    dependencies `build_work_items` has; both are replaced so the test exercises
    filtering logic and nothing else.
    """
    r = SpindumpAnalysisRunner()
    r.repo_path = str(tmp_path / "repo")
    os.makedirs(r.repo_path, exist_ok=True)

    monkeypatch.setattr(r, "_seed_knowledge_store", lambda processes: None)
    monkeypatch.setattr(
        type(r), "get_file_content_provider", staticmethod(lambda: FakeIndex())
    )
    return r


def _ids(work_items):
    return [w.spindump_id for w in work_items]


# ----------------------------------------------------------------------
# Process selection
# ----------------------------------------------------------------------


def test_config_processes_filters_to_the_right_threads(runner):
    """Only `abm-helper` is configured, so `runningboardd`'s thread never
    becomes a work item."""
    work = runner.build_work_items(
        {"processes": ["abm-helper"], "require_repo_files": False}, FIXTURE_SPINDUMP
    )
    assert all(w.process_name == "abm-helper" for w in work)
    assert not any("runningboardd" in w.spindump_id for w in work)


def test_processes_can_be_selected_by_bundle_identifier(runner):
    work = runner.build_work_items(
        {"processes": ["com.apple.abm.helper"], "require_repo_files": False},
        FIXTURE_SPINDUMP,
    )
    assert work and all(w.process_name == "abm-helper" for w in work)


def test_cli_processes_override_the_config_list(runner):
    """`--processes runningboardd` must win over `"processes": ["abm-helper"]`."""
    runner.process_overrides = ["runningboardd"]
    work = runner.build_work_items(
        {
            "processes": ["abm-helper"],
            "require_repo_files": False,
            "skip_idle_threads": False,
        },
        FIXTURE_SPINDUMP,
    )
    assert work and all(w.process_name == "runningboardd" for w in work)


def test_no_processes_configured_yields_no_work(runner, caplog):
    """Analyzing every process in a system-wide spindump is never the intent."""
    import logging

    with caplog.at_level(logging.ERROR):
        work = runner.build_work_items({}, FIXTURE_SPINDUMP)
    assert work == []
    assert any("No processes selected" in r.message for r in caplog.records)


def test_unknown_process_yields_no_work(runner, caplog):
    import logging

    with caplog.at_level(logging.ERROR):
        work = runner.build_work_items({"processes": ["not-a-process"]}, FIXTURE_SPINDUMP)
    assert work == []


# ----------------------------------------------------------------------
# Idle filtering
# ----------------------------------------------------------------------


def test_idle_filter_is_on_when_the_config_omits_the_key(runner):
    """Guards `config.get("skip_idle_threads", True)`.

    Reading `config.get("skip_idle_threads")` would yield None → falsy → no
    filtering, silently flipping the documented default off for every config
    that never mentions the key. `ABM.Trace.RunLoop` is the single-branch
    parked thread that must disappear.
    """
    work = runner.build_work_items(
        {"processes": ["abm-helper"], "require_repo_files": False}, FIXTURE_SPINDUMP
    )
    labels = [w.thread_label for w in work]
    assert "ABM.Trace.RunLoop" not in labels
    # The main thread (blocked in product code) and the encoder both survive.
    assert set(labels) == {"com.apple.main-thread", "ABM.Encoder"}


def test_config_can_disable_idle_filtering(runner):
    work = runner.build_work_items(
        {
            "processes": ["abm-helper"],
            "require_repo_files": False,
            "skip_idle_threads": False,
        },
        FIXTURE_SPINDUMP,
    )
    assert "ABM.Trace.RunLoop" in [w.thread_label for w in work]


def test_cli_no_skip_idle_threads_overrides_a_true_config(runner):
    runner.skip_idle_override = False
    work = runner.build_work_items(
        {
            "processes": ["abm-helper"],
            "require_repo_files": False,
            "skip_idle_threads": True,
        },
        FIXTURE_SPINDUMP,
    )
    assert "ABM.Trace.RunLoop" in [w.thread_label for w in work]


def test_min_thread_samples_floor_applies(runner):
    """The encoder thread has 120 samples; a floor of 200 drops it."""
    work = runner.build_work_items(
        {
            "processes": ["abm-helper"],
            "require_repo_files": False,
            "min_thread_samples": 200,
        },
        FIXTURE_SPINDUMP,
    )
    assert "ABM.Encoder" not in [w.thread_label for w in work]


# ----------------------------------------------------------------------
# require_repo_files
# ----------------------------------------------------------------------


def test_require_repo_files_skips_threads_with_no_overlap(runner, caplog):
    """`runningboardd`'s only thread is entirely system + kernel frames."""
    import logging

    runner.process_overrides = ["runningboardd"]
    with caplog.at_level(logging.INFO):
        work = runner.build_work_items(
            {"skip_idle_threads": False, "require_repo_files": True}, FIXTURE_SPINDUMP
        )
    assert work == []
    assert any("no repo-file overlap" in r.message for r in caplog.records)


def test_require_repo_files_false_keeps_them(runner):
    runner.process_overrides = ["runningboardd"]
    work = runner.build_work_items(
        {"skip_idle_threads": False, "require_repo_files": False}, FIXTURE_SPINDUMP
    )
    assert len(work) == 1
    assert work[0].resolved_files == ()


def test_resolved_files_are_populated_from_the_index(runner, monkeypatch):
    """An index hit on a product symbol becomes a repo-relative path on the work item."""
    index = FakeIndex(
        {"ABMSampleEncoder.mm": [os.path.join(runner.repo_path, "Sources/ABMSampleEncoder.mm")]}
    )
    monkeypatch.setattr(
        type(runner), "get_file_content_provider", staticmethod(lambda: index)
    )
    work = runner.build_work_items({"processes": ["abm-helper"]}, FIXTURE_SPINDUMP)
    encoder = next(w for w in work if w.thread_label == "ABM.Encoder")
    assert encoder.resolved_files == ("Sources/ABMSampleEncoder.mm",)


# ----------------------------------------------------------------------
# Work item shape
# ----------------------------------------------------------------------


def test_work_item_fields_are_populated(runner):
    work = runner.build_work_items(
        {"processes": ["abm-helper"], "require_repo_files": False}, FIXTURE_SPINDUMP
    )
    main = next(w for w in work if w.thread_label == "com.apple.main-thread")

    assert main.spindump_id == "spindump_abm-helper_0xcb3"
    assert main.process_name == "abm-helper"
    assert main.pid == 208
    assert main.thread_id == "0xcb3"
    assert main.sample_count == 500
    assert "## Callstack tree" in main.prompt_content
    assert main.signature_text.startswith("abm-helper [208] thread 0xcb3")
    assert main.callstack_data["thread_id"] == "0xcb3"
    # Grep seeds must be product symbols, not CoreFoundation.
    assert main.symbol_hints == ("abm::HelperServerInternal::isBusy()",)


def test_spindump_ids_are_unique_across_threads(runner):
    work = runner.build_work_items(
        {
            "processes": ["abm-helper", "runningboardd"],
            "require_repo_files": False,
            "skip_idle_threads": False,
        },
        FIXTURE_SPINDUMP,
    )
    assert len(_ids(work)) == len(set(_ids(work)))


# ----------------------------------------------------------------------
# spindump_id construction
#
# Thread ids are NOT unique within a process: a spindump reuses a tid across
# recycled workqueue threads and prints merged ids like `0x8064,0x8268,0x83c8`.
# Measured on the real file: `conversationd` shows `0x8064` on five separate
# threads. Without disambiguation every one produces the same id and their
# result files overwrite each other on disk.
# ----------------------------------------------------------------------


def test_repeated_thread_ids_get_distinct_spindump_ids():
    seen = {}
    make = SpindumpAnalysisRunner._make_spindump_id
    ids = [make("conversationd", "0x8064", seen) for _ in range(3)]
    assert ids == [
        "spindump_conversationd_0x8064",
        "spindump_conversationd_0x8064-dup2",
        "spindump_conversationd_0x8064-dup3",
    ]
    assert len(set(ids)) == 3


def test_merged_thread_ids_are_filename_safe():
    """`0x8064,0x8268,0x83c8` must not lose its commas into a collision.

    The subscriber's filename sanitizer strips `,`, so two different merged
    tids could otherwise collapse onto one file.
    """
    seen = {}
    make = SpindumpAnalysisRunner._make_spindump_id
    merged = make("conversationd", "0x8064,0x8268,0x83c8", seen)
    assert merged == "spindump_conversationd_0x8064-0x8268-0x83c8"
    assert "," not in merged


def test_spindump_ids_survive_the_subscriber_filename_sanitizer():
    """Every generated id must map to a distinct on-disk filename."""
    from hindsight.results_store.spindump_analysys_results_local_fs_subscriber import (
        SpindumpAnalysysResultsLocalFSSubscriber,
    )

    seen = {}
    make = SpindumpAnalysisRunner._make_spindump_id
    ids = [
        make("conversationd", tid, seen)
        for tid in ["0x8064", "0x8064", "0x8064,0x8268", "0x8064-0x8268", "0x840b"]
    ]
    sub = SpindumpAnalysysResultsLocalFSSubscriber("/tmp")
    filenames = [sub._generate_filename({"spindump_id": i}) for i in ids]
    assert len(set(filenames)) == len(ids)


def test_ids_are_disambiguated_per_process_not_globally(runner):
    """Two processes may each legitimately have a thread `0x1`; neither should
    be suffixed on account of the other."""
    seen_a, seen_b = {}, {}
    make = SpindumpAnalysisRunner._make_spindump_id
    assert make("procA", "0x1", seen_a) == "spindump_procA_0x1"
    assert make("procB", "0x1", seen_b) == "spindump_procB_0x1"


def test_missing_file_content_provider_degrades_to_grep_seeds(runner, monkeypatch):
    """No index → no resolved files, but the run still proceeds."""

    def _boom():
        raise RuntimeError("FileContentProvider has not been initialized")

    monkeypatch.setattr(type(runner), "get_file_content_provider", staticmethod(_boom))
    work = runner.build_work_items({"processes": ["abm-helper"]}, FIXTURE_SPINDUMP)
    assert work
    assert all(w.resolved_files == () for w in work)
    assert any(w.unresolved_identifiers for w in work)


# ----------------------------------------------------------------------
# Registry pre-check
# ----------------------------------------------------------------------


def test_registry_pre_check_skips_already_analyzed_threads(runner, tmp_path):
    """A thread whose signature is in the registry must not reach the pipeline."""
    from hindsight.progress_util.analyzed_records_registry import AnalyzedRecordsRegistry

    work = runner.build_work_items(
        {"processes": ["abm-helper"], "require_repo_files": False}, FIXTURE_SPINDUMP
    )
    assert len(work) == 2

    registry = AnalyzedRecordsRegistry(
        "spindump_test", stored_results_directory=str(tmp_path / "registry")
    )
    registry.add_analyzed(work[0].signature_text)
    runner.analyzed_records_registry = registry

    unanalyzed = [
        w for w in work if not registry.is_analyzed(w.signature_text)
    ]
    assert len(unanalyzed) == 1
    assert unanalyzed[0].spindump_id == work[1].spindump_id


def test_cache_check_sync_consults_the_registry(runner, tmp_path):
    from hindsight.progress_util.analyzed_records_registry import AnalyzedRecordsRegistry

    work = runner.build_work_items(
        {"processes": ["abm-helper"], "require_repo_files": False}, FIXTURE_SPINDUMP
    )[0]

    registry = AnalyzedRecordsRegistry(
        "spindump_test2", stored_results_directory=str(tmp_path / "registry2")
    )
    runner.analyzed_records_registry = registry
    runner.results_publisher = None

    assert runner._cache_check_sync(work) is False
    registry.add_analyzed(work.signature_text)
    assert runner._cache_check_sync(work) is True


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------


def test_cli_defaults_match_the_documented_values():
    args = build_arg_parser().parse_args(
        ["-c", "cfg.json", "-r", "/repo", "-s", "dump.txt"]
    )
    assert args.max_analysis_workers == 2
    assert args.num_threads_to_analyze == 50
    assert args.processes is None
    assert args.no_skip_idle_threads is False
    assert args.out_dir.endswith("llm_artifacts")


def test_cli_accepts_multiple_processes():
    args = build_arg_parser().parse_args(
        ["-c", "cfg.json", "-r", "/repo", "-s", "dump.txt", "--processes", "a", "b", "c"]
    )
    assert args.processes == ["a", "b", "c"]


def test_cli_requires_config_and_repo():
    with pytest.raises(SystemExit):
        build_arg_parser().parse_args(["-s", "dump.txt"])


def test_cli_report_only_mode_does_not_require_spindump():
    args = build_arg_parser().parse_args(
        ["-c", "cfg.json", "-r", "/repo", "--generate-report-from-existing-issues"]
    )
    assert args.generate_report_from_existing_issues is True
    assert args.spindump is None


# ----------------------------------------------------------------------
# Report payload
# ----------------------------------------------------------------------


def test_results_to_issues_attaches_callstack_and_thread_identity():
    results = [
        {
            "results": [{"issue": "main thread stalls", "severity": "critical"}],
            "spindump_id": "spindump_abm-helper_0xcb3",
            "process_name": "abm-helper",
            "pid": 208,
            "thread_id": "0xcb3",
            "thread_label": "com.apple.main-thread",
            "sample_count": 500,
            "callstack": ["abm-helper [208] thread 0xcb3", "start"],
            "callstack_data": {"sample_count": 500},
        }
    ]
    issues = SpindumpAnalysisRunner._results_to_issues(results)
    assert len(issues) == 1
    issue = issues[0]
    assert issue["Callstack"] == "abm-helper [208] thread 0xcb3\nstart"
    assert issue["original_callstack"] == {"sample_count": 500}
    assert issue["spindump_id"] == "spindump_abm-helper_0xcb3"
    assert issue["thread_label"] == "com.apple.main-thread"
    assert issue["sample_count"] == 500


def test_results_to_issues_does_not_clobber_existing_fields():
    results = [
        {
            "results": [{"issue": "x", "Callstack": "already set", "pid": 999}],
            "pid": 208,
            "callstack": ["a", "b"],
        }
    ]
    issue = SpindumpAnalysisRunner._results_to_issues(results)[0]
    assert issue["Callstack"] == "already set"
    assert issue["pid"] == 999


def test_results_to_issues_handles_a_result_with_no_issue_list():
    results = [{"issue": "single-result format", "severity": "low"}]
    assert SpindumpAnalysisRunner._results_to_issues(results) == results


# ----------------------------------------------------------------------
# Issue-filter categories
#
# The shared `CategoryBasedFilter` allows only `logicBug` and `performance`.
# Spindump's highest-value findings are `concurrency` ones — main-thread
# blocking, lock contention, priority inversion. Without widening the list a
# stalled-main-thread finding is dropped before it reaches the report.
# ----------------------------------------------------------------------


def test_concurrency_findings_are_not_dropped_by_the_category_filter(runner, monkeypatch):
    captured = {}

    def _fake_create_unified_filter(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(
        "hindsight.issue_filter.create_unified_filter", _fake_create_unified_filter
    )
    from hindsight.utils.output_directory_provider import get_output_directory_provider

    get_output_directory_provider().configure(runner.repo_path, "/tmp/spindump-cat-test")

    runner._initialize_unified_issue_filter("key", {}, enable_llm_filtering=False)

    extra = captured["additional_allowed_categories"]
    assert "concurrency" in extra
    assert "resourceManagement" in extra
    assert "memoryManagement" in extra


def test_config_supplied_categories_are_preserved(runner, monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "hindsight.issue_filter.create_unified_filter",
        lambda **kwargs: captured.update(kwargs) or object(),
    )
    from hindsight.utils.output_directory_provider import get_output_directory_provider

    get_output_directory_provider().configure(runner.repo_path, "/tmp/spindump-cat-test")

    runner._initialize_unified_issue_filter(
        "key",
        {"additional_allowed_categories": ["security"]},
        enable_llm_filtering=False,
    )
    assert "security" in captured["additional_allowed_categories"]
    assert "concurrency" in captured["additional_allowed_categories"]


def test_the_sb_prompt_categories_are_all_allowed():
    """The four categories the Sb prompt offers the model must all survive
    filtering — otherwise the prompt instructs the model to produce findings
    the pipeline then silently discards."""
    from hindsight.issue_filter.category_filter import CategoryBasedFilter

    prompt = (
        Path(__file__).parent.parent.parent
        / "core"
        / "prompts"
        / "spindumpAnalysisProcess.md"
    ).read_text(encoding="utf-8")

    offered = {
        "performance",
        "memoryManagement",
        "concurrency",
        "resourceManagement",
    }
    for category in offered:
        assert category in prompt, f"{category} is no longer offered by the Sb prompt"

    allowed = CategoryBasedFilter.ALLOWED_CATEGORIES | {
        "concurrency",
        "resourceManagement",
        "memoryManagement",
    }
    assert offered <= allowed



# ----------------------------------------------------------------------
# Issue accounting
#
# An empty report has two very different causes: the LLM cleared every
# thread, or the filters ate real findings. The run log must distinguish them.
# ----------------------------------------------------------------------


def test_accounting_warns_when_the_filters_ate_every_finding(runner, caplog):
    runner._issues_reported_by_llm = 3
    runner._issues_dropped_by_filter = 3

    with caplog.at_level("INFO"):
        runner._log_issue_accounting()

    text = caplog.text
    assert "LLM reported 3, filters dropped 3, 0 kept" in text
    assert "dropped_issues/" in text
    assert any(r.levelname == "WARNING" for r in caplog.records)


def test_accounting_explains_a_genuinely_empty_analysis(runner, caplog):
    with caplog.at_level("INFO"):
        runner._log_issue_accounting()

    assert "LLM reported 0, filters dropped 0, 0 kept" in caplog.text
    assert "blameless" in caplog.text
    assert not any(r.levelname == "WARNING" for r in caplog.records)


def test_accounting_stays_quiet_when_findings_survive(runner, caplog):
    runner._issues_reported_by_llm = 2
    runner._issues_dropped_by_filter = 1

    with caplog.at_level("INFO"):
        runner._log_issue_accounting()

    assert "LLM reported 2, filters dropped 1, 1 kept" in caplog.text
    assert not any(r.levelname == "WARNING" for r in caplog.records)


def test_the_sb_retry_guidance_offers_the_same_categories_as_the_prompt():
    """The retry path used to advertise `main-thread-blocking | ipc | polling |
    priority` as `category` values — none of which survive the Level 1 filter,
    so a retried analysis would have its findings discarded."""
    from hindsight.llm.stages import stage_sb_spindump_analysis

    guidance = stage_sb_spindump_analysis("sys").fallback_guidance(None)

    for category in (
        "performance",
        "memoryManagement",
        "concurrency",
        "resourceManagement",
    ):
        assert category in guidance
    assert '"category": "string — e.g. main-thread-blocking' not in guidance
