"""
Tests for `DataFlowAnalysisRunner._clean_repo_artifacts` (Phase 6.3 of the
remediation plan): `--clean` must not delete the shared `knowledge.db` (the
code, diff, and trace analyzers also learn into it for this repo); only the
new `--clean-knowledge` flag resets it.
"""

import pytest

from hindsight.analyzers.data_flow_analyzer import DataFlowAnalysisRunner


def _seed_artifacts(repo_artifacts_dir):
    repo_artifacts_dir.mkdir(parents=True)
    (repo_artifacts_dir / "knowledge.db").write_text("db")
    (repo_artifacts_dir / "knowledge.db-wal").write_text("wal")
    (repo_artifacts_dir / "knowledge.db-shm").write_text("shm")
    (repo_artifacts_dir / "call_tree.json").write_text("{}")
    (repo_artifacts_dir / "data_flow_analysis").mkdir()
    (repo_artifacts_dir / "data_flow_analysis" / "internal_flow_issues.json").write_text("[]")


def test_clean_keeps_knowledge_db(tmp_path):
    repo_artifacts_dir = tmp_path / "out" / "App"
    _seed_artifacts(repo_artifacts_dir)

    DataFlowAnalysisRunner()._clean_repo_artifacts(str(repo_artifacts_dir), str(tmp_path / "out"))

    assert (repo_artifacts_dir / "knowledge.db").exists()
    assert (repo_artifacts_dir / "knowledge.db-wal").exists()
    assert (repo_artifacts_dir / "knowledge.db-shm").exists()
    assert not (repo_artifacts_dir / "call_tree.json").exists()
    assert not (repo_artifacts_dir / "data_flow_analysis").exists()


def test_clean_knowledge_deletes_everything(tmp_path):
    repo_artifacts_dir = tmp_path / "out" / "App"
    _seed_artifacts(repo_artifacts_dir)

    DataFlowAnalysisRunner()._clean_repo_artifacts(
        str(repo_artifacts_dir), str(tmp_path / "out"), clean_knowledge=True
    )

    assert not repo_artifacts_dir.exists()


def test_clean_with_no_existing_artifacts_is_a_no_op(tmp_path):
    repo_artifacts_dir = tmp_path / "out" / "App"

    DataFlowAnalysisRunner()._clean_repo_artifacts(str(repo_artifacts_dir), str(tmp_path / "out"))

    assert not repo_artifacts_dir.exists()


def test_clean_refuses_to_delete_the_output_base_dir(tmp_path):
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    with pytest.raises(RuntimeError):
        DataFlowAnalysisRunner()._clean_repo_artifacts(str(out_dir), str(out_dir))


def test_clean_refuses_to_delete_home_directory(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr(os.path, "expanduser", lambda p: str(tmp_path) if p == "~" else p)

    with pytest.raises(RuntimeError):
        DataFlowAnalysisRunner()._clean_repo_artifacts(str(tmp_path), None)
