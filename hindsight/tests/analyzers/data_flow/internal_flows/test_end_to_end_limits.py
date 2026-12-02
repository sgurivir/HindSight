"""
End-to-end tests of `--check-data-flows` for reproduction steps,
`--num-data-flows-to-analyze` and the directory/file filters, on the fixture
repository with a scripted LLM (see test_end_to_end.py).
"""

import json
import shutil

from hindsight.analyzers.data_flow.internal_flows import artifacts
from hindsight.analyzers.data_flow.internal_flows import pipeline as pipeline_module
from hindsight.analyzers.data_flow.internal_flows.pipeline import InternalFlowSettings
from hindsight.utils.output_directory_provider import get_output_directory_provider

from .test_end_to_end import FIXTURE_DIR, _CONTRACT, _NIL_FINDING, _block, run_internal_flows

_STEPS = [
    {"step": "Call logout().", "function": "Session::logout()", "file": "Session.swift", "start_line": 17, "end_line": 19},
    {"step": "Call sendRequest(); the force unwrap of authToken crashes.", "function": "Session::sendRequest()",
     "file": "Session.swift", "start_line": 23, "end_line": 23},
]


class _ScriptedLLM:
    """Counts requests per phase; reports the nil finding (with steps) in `finding_file`."""

    def __init__(self, finding_file="Session.swift"):
        self.finding_file = finding_file
        self.contracts = 0
        self.checks = 0

    async def __call__(self, system_prompt, messages):
        if '"verdict"' in system_prompt:
            return _block({"verdict": "confirmed", "reason": "scripted"})
        if '"findings"' in system_prompt:
            self.checks += 1
            if "prop:Session.authToken" in messages[0]["content"]:
                finding = {**_NIL_FINDING, "file": self.finding_file, "reproduction_steps": _STEPS}
                return _block({"findings": [finding]})
            return _block({"findings": []})
        self.contracts += 1
        return _block({"contract": dict(_CONTRACT)})


def _setup(tmp_path, monkeypatch, max_new_flows=None, **settings):
    repo = tmp_path / "repos" / "Fixture"
    if not repo.exists():
        shutil.copytree(FIXTURE_DIR, repo)
    out_dir = tmp_path / "out"
    get_output_directory_provider().configure(str(repo), str(out_dir))

    def _settings(config, max_workers):
        return InternalFlowSettings(max_workers=max_workers, rate_limit=100_000, retry_backoff_seconds=0,
                                    max_new_flows=max_new_flows, **settings)

    monkeypatch.setattr(pipeline_module.InternalFlowSettings, "from_config", staticmethod(_settings))
    config = {"path_to_repo": str(repo), "astCallGraphDir": str(repo), "output_base_dir": str(out_dir)}
    return config, out_dir / "Fixture"


def test_issues_and_report_carry_reproduction_steps(tmp_path, monkeypatch):
    config, artifacts_dir = _setup(tmp_path, monkeypatch)

    issues = run_internal_flows(config, _ScriptedLLM(), max_workers=2)

    assert [s["step"] for s in issues[0]["reproduction_steps"]] == [s["step"] for s in _STEPS]
    report = next((artifacts_dir / "results" / "html_reports").glob("internal_flow_analysis_*.html")).read_text()
    assert "Call sendRequest(); the force unwrap of authToken crashes." in report
    assert "renderReproductionSteps" in report


def test_num_data_flows_limits_checks_and_contracts_and_resumes(tmp_path, monkeypatch):
    unlimited = _ScriptedLLM()
    config, _ = _setup(tmp_path / "unlimited", monkeypatch)
    run_internal_flows(config, unlimited, max_workers=2)
    assert unlimited.checks > 2

    limited = _ScriptedLLM()
    config, artifacts_dir = _setup(tmp_path / "limited", monkeypatch, max_new_flows=1)
    run_internal_flows(config, limited, max_workers=2)
    assert limited.checks == 1
    assert 0 < limited.contracts < unlimited.contracts

    # The next run checks the next unit and reuses the first one's result.
    run_internal_flows(config, limited, max_workers=2)
    assert limited.checks == 2
    cache = json.loads((artifacts_dir / "data_flow_analysis" / artifacts.LOGIC_CHECK_CACHE_FILE).read_text())
    assert len(cache) == 2


def test_num_data_flows_is_not_limited_by_the_item_unit_and_function_caps(tmp_path, monkeypatch):
    unlimited = _ScriptedLLM()
    config, _ = _setup(tmp_path / "unlimited", monkeypatch)
    run_internal_flows(config, unlimited, max_workers=2)
    assert unlimited.checks > 2

    # Caps of 1 would allow a single unit, but --num-data-flows-to-analyze lifts them.
    capped = _ScriptedLLM()
    config, _ = _setup(tmp_path / "capped", monkeypatch, max_new_flows=1_000,
                       max_data_items=1, max_work_units=1, max_functions=1)
    run_internal_flows(config, capped, max_workers=2)
    assert capped.checks == unlimited.checks
    assert capped.contracts == unlimited.contracts


def test_num_data_flows_checks_n_new_units_on_top_of_earlier_ones(tmp_path, monkeypatch):
    llm = _ScriptedLLM()
    config, artifacts_dir = _setup(tmp_path, monkeypatch, max_new_flows=1, max_data_items=1, max_work_units=1)
    run_internal_flows(config, llm, max_workers=2)
    assert llm.checks == 1

    # Earlier units are reused, not counted: the second run checks 2 new ones even though the caps are 1.
    config, _ = _setup(tmp_path, monkeypatch, max_new_flows=2, max_data_items=1, max_work_units=1)
    run_internal_flows(config, llm, max_workers=2)
    assert llm.checks == 3
    cache = json.loads((artifacts_dir / "data_flow_analysis" / artifacts.LOGIC_CHECK_CACHE_FILE).read_text())
    assert len(cache) == 3


def test_issues_located_in_excluded_files_are_not_reported(tmp_path, monkeypatch):
    config, _ = _setup(tmp_path, monkeypatch)
    config["exclude_directories"] = ["Generated"]

    issues = run_internal_flows(
        config, _ScriptedLLM(finding_file="Generated/Session+Gen.swift"), max_workers=2
    )

    assert issues == []

