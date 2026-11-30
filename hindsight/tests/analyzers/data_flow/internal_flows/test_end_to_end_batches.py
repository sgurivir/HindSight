"""
End-to-end tests of the batches of `--check-data-flows`: issues are written
after every batch, so a run stopped early leaves issues to report, and the next
run resumes where it stopped. Uses the fixture repository and a scripted LLM
(see test_end_to_end.py).
"""

import json
import shutil

import pytest

from hindsight.analyzers.data_flow.internal_flows import artifacts
from hindsight.analyzers.data_flow.internal_flows import pipeline as pipeline_module
from hindsight.analyzers.data_flow.internal_flows.pipeline import InternalFlowSettings
from hindsight.analyzers.data_flow_analyzer import DataFlowAnalysisRunner
from hindsight.utils.output_directory_provider import get_output_directory_provider

from .test_end_to_end import FIXTURE_DIR, _CONTRACT, _NIL_FINDING, _block, run_internal_flows


class _ScriptedLLM:
    """
    Reports the nil finding for the authToken units. With `stop_after_finding`,
    the first logic check after a finding raises KeyboardInterrupt, like Ctrl-C.
    """

    def __init__(self, stop_after_finding=False):
        self.stop_after_finding = stop_after_finding
        self.found = False
        self.checks = 0

    async def __call__(self, system_prompt, messages):
        if '"verdict"' in system_prompt:
            return _block({"verdict": "confirmed", "reason": "scripted"})
        if '"findings"' in system_prompt:
            if self.stop_after_finding and self.found:
                raise KeyboardInterrupt
            self.checks += 1
            if "prop:Session.authToken" in messages[0]["content"]:
                self.found = True
                return _block({"findings": [_NIL_FINDING]})
            return _block({"findings": []})
        return _block({"contract": dict(_CONTRACT)})


def _setup(tmp_path, monkeypatch, batch_size):
    repo = tmp_path / "repos" / "Fixture"
    if not repo.exists():
        shutil.copytree(FIXTURE_DIR, repo)
    out_dir = tmp_path / "out"
    get_output_directory_provider().configure(str(repo), str(out_dir))

    def _settings(config, max_workers):
        return InternalFlowSettings(max_workers=max_workers, rate_limit=100_000, retry_backoff_seconds=0,
                                    batch_size=batch_size)

    monkeypatch.setattr(pipeline_module.InternalFlowSettings, "from_config", staticmethod(_settings))
    config = {"path_to_repo": str(repo), "astCallGraphDir": str(repo), "output_base_dir": str(out_dir)}
    return config, repo, out_dir


def _run(config, llm):
    return run_internal_flows(config, llm, max_workers=1)


def test_batches_find_the_same_issues_as_one_batch(tmp_path, monkeypatch):
    config, _, _ = _setup(tmp_path / "one", monkeypatch, batch_size=1000)
    one_batch = _run(config, _ScriptedLLM())
    config, _, _ = _setup(tmp_path / "many", monkeypatch, batch_size=1)
    many_batches = _run(config, _ScriptedLLM())

    assert [issue["summary"] for issue in many_batches] == [_NIL_FINDING["summary"]]
    assert many_batches == one_batch


def test_stopped_run_leaves_issues_to_report_and_resumes(tmp_path, monkeypatch):
    full = _ScriptedLLM()
    config, _, _ = _setup(tmp_path / "full", monkeypatch, batch_size=1)
    _run(config, full)

    stopped = _ScriptedLLM(stop_after_finding=True)
    config, repo, out_dir = _setup(tmp_path / "stopped", monkeypatch, batch_size=1)
    with pytest.raises(KeyboardInterrupt):
        _run(config, stopped)

    # The batches before the stop wrote their issues; the rest are listed as not checked.
    data_flow_dir = out_dir / "Fixture" / "data_flow_analysis"
    issues = json.loads((data_flow_dir / artifacts.INTERNAL_FLOW_ISSUES_FILE).read_text())
    assert [issue["summary"] for issue in issues] == [_NIL_FINDING["summary"]]
    not_checked = json.loads((data_flow_dir / artifacts.LOGIC_CHECK_SKIPPED_UNITS_FILE).read_text())
    assert len(not_checked) == full.checks - stopped.checks > 0

    assert DataFlowAnalysisRunner().generate_report_from_existing_issues(
        str(repo), str(out_dir), check_data_flows=True
    )
    reports = list((out_dir / "Fixture" / "results" / "html_reports").glob("internal_flow_analysis_*.html"))
    assert len(reports) == 1 and "authToken" in reports[0].read_text()

    # The next run checks only the units the stopped run did not reach.
    resumed = _ScriptedLLM()
    config, _, _ = _setup(tmp_path / "stopped", monkeypatch, batch_size=1)
    _run(config, resumed)
    assert stopped.checks + resumed.checks == full.checks
    assert json.loads((data_flow_dir / artifacts.LOGIC_CHECK_SKIPPED_UNITS_FILE).read_text()) == []

