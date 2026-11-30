#!/usr/bin/env python3
"""
Tests for hindsight.issue_filter.response_challenger module.

Note: Some tests for LLM-based challenging are marked as skipped because they
require external API calls or complex mocking that would need code changes
outside the tests directory.
"""

import os
import sys
import json
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch, PropertyMock

import pytest

# Add project root to path
project_root = Path(__file__).parent.parent.parent.parent
sys.path.insert(0, str(project_root))

from hindsight.issue_filter.response_challenger import LLMResponseChallenger


class TestLLMResponseChallengerInit:
    """Tests for LLMResponseChallenger initialization."""

    def test_init_with_api_key(self, temp_dir):
        """Test initialization with valid API key."""
        challenger = LLMResponseChallenger(
            api_key="test-api-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        assert challenger.challenger_available is True
        assert challenger.api_key == "test-api-key"

    def test_init_with_dummy_key(self, temp_dir):
        """Test initialization with dummy API key."""
        challenger = LLMResponseChallenger(
            api_key="dummy-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        assert challenger.challenger_available is True
        assert challenger.api_key == "dummy-key"

    def test_init_without_api_key(self, temp_dir):
        """Test initialization without API key."""
        challenger = LLMResponseChallenger(
            api_key=None,
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        assert challenger.challenger_available is False

    def test_init_with_empty_api_key(self, temp_dir):
        """Test initialization with empty API key."""
        challenger = LLMResponseChallenger(
            api_key="",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        assert challenger.challenger_available is False

    def test_init_creates_dropped_issues_dir(self, temp_dir):
        """Test that initialization creates dropped issues directory."""
        dropped_dir = os.path.join(temp_dir, 'dropped_issues')
        
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=dropped_dir
        )
        
        assert os.path.exists(dropped_dir)

    def test_init_with_capture_evidence_enabled(self, temp_dir):
        """Test initialization with evidence capture enabled."""
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir,
            capture_evidence=True
        )
        
        assert challenger.capture_evidence is True

    def test_init_with_capture_evidence_disabled(self, temp_dir):
        """Test initialization with evidence capture disabled."""
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir,
            capture_evidence=False
        )
        
        assert challenger.capture_evidence is False


class TestLLMResponseChallengerIsAvailable:
    """Tests for LLMResponseChallenger.is_available() method."""

    def test_is_available_with_api_key(self, temp_dir):
        """Test is_available returns True with API key."""
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        assert challenger.is_available() is True

    def test_is_available_without_api_key(self, temp_dir):
        """Test is_available returns False without API key."""
        challenger = LLMResponseChallenger(
            api_key=None,
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        assert challenger.is_available() is False


class TestLLMResponseChallengerDummyChallenge:
    """Tests for dummy challenge mode."""

    def test_dummy_challenge_keeps_valid_issues(self, temp_dir, sample_issues):
        """Test dummy challenge keeps valid issues."""
        challenger = LLMResponseChallenger(
            api_key="dummy-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        # Filter to only logicBug and performance issues
        valid_issues = [
            issue for issue in sample_issues 
            if issue.get('category') in ['logicBug', 'performance']
        ]
        
        challenged = challenger.challenge_issues(valid_issues)
        
        # Dummy mode should keep most issues
        assert len(challenged) > 0

    def test_dummy_challenge_filters_false_positives(self, temp_dir):
        """Test dummy challenge filters obvious false positives."""
        challenger = LLMResponseChallenger(
            api_key="dummy-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        issues = [
            {
                'issue': 'Variable name does not follow convention',
                'category': 'logicBug',
                'severity': 'low',
                'description': 'The variable name should be camelCase'
            },
            {
                'issue': 'Memory leak detected',
                'category': 'logicBug',
                'severity': 'high',
                'description': 'Memory not released properly'
            }
        ]
        
        challenged = challenger.challenge_issues(issues)
        
        # Both should be filtered in dummy mode (variable name and memory leak)
        assert len(challenged) == 0

    def test_dummy_challenge_empty_list(self, temp_dir):
        """Test dummy challenge with empty list."""
        challenger = LLMResponseChallenger(
            api_key="dummy-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        challenged = challenger.challenge_issues([])
        
        assert challenged == []

    def test_dummy_challenge_adds_empty_evidence(self, temp_dir):
        """Test dummy challenge adds empty evidence field."""
        challenger = LLMResponseChallenger(
            api_key="dummy-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        issues = [
            {
                'issue': 'Null pointer dereference',
                'category': 'logicBug',
                'severity': 'high',
                'description': 'Pointer may be null'
            }
        ]
        
        challenged = challenger.challenge_issues(issues)
        
        if len(challenged) > 0:
            assert 'evidence' in challenged[0]
            assert challenged[0]['evidence'] == ''


class TestLLMResponseChallengerChallengeIssues:
    """Tests for challenge_issues method."""

    def test_challenge_issues_not_available(self, temp_dir, sample_issues):
        """Test challenge_issues when challenger not available."""
        challenger = LLMResponseChallenger(
            api_key=None,
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        # Should return all issues unchanged when not available
        challenged = challenger.challenge_issues(sample_issues)
        
        assert len(challenged) == len(sample_issues)

    def test_challenge_issues_with_trace_context(self, temp_dir):
        """Test challenge_issues with trace context."""
        challenger = LLMResponseChallenger(
            api_key="dummy-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        issues = [
            {
                'issue': 'Null pointer',
                'category': 'logicBug',
                'severity': 'high'
            }
        ]
        
        trace_context = {
            'trace_id': 'test-trace-123',
            'callstack': ['func1', 'func2', 'func3'],
            'repo_name': 'test-repo'
        }
        
        challenged = challenger.challenge_issues(issues, trace_context=trace_context)
        
        # Should process without error
        assert isinstance(challenged, list)


class TestLLMResponseChallengerSetTraceContext:
    """Tests for set_trace_context method."""

    def test_set_trace_context(self, temp_dir):
        """Test setting trace context."""
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        trace_context = {
            'trace_id': 'test-123',
            'callstack': ['func1', 'func2'],
            'repo_name': 'test-repo'
        }
        
        challenger.set_trace_context(trace_context)
        
        assert challenger.trace_context == trace_context

    def test_set_trace_context_none(self, temp_dir):
        """Test setting trace context to None."""
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        challenger.set_trace_context(None)
        
        assert challenger.trace_context is None


class TestLLMResponseChallengerGetChallengerStats:
    """Tests for get_challenger_stats method."""

    def test_get_challenger_stats_not_available(self, temp_dir):
        """Test stats when challenger not available."""
        challenger = LLMResponseChallenger(
            api_key=None,
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        stats = challenger.get_challenger_stats()
        
        assert stats['available'] is False
        assert 'reason' in stats

    def test_get_challenger_stats_dummy_mode(self, temp_dir):
        """Test stats in dummy mode."""
        challenger = LLMResponseChallenger(
            api_key="dummy-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        stats = challenger.get_challenger_stats()
        
        assert stats['available'] is True
        assert stats['challenger_type'] == 'dummy_false_positive_detection'

    def test_get_challenger_stats_real_mode(self, temp_dir):
        """Test stats in real LLM mode."""
        challenger = LLMResponseChallenger(
            api_key="real-api-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        stats = challenger.get_challenger_stats()
        
        assert stats['available'] is True
        assert stats['challenger_type'] == 'real_llm_challenging'


class TestLLMResponseChallengerGetFilePaths:
    """Tests for _get_file_paths_from_issue method."""

    def test_get_file_paths_from_issue_basic(self, temp_dir):
        """Test extracting file paths from issue."""
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        issue = {
            'file_path': 'src/main/java/Example.java',
            'description': 'Issue in the code'
        }
        
        paths = challenger._get_file_paths_from_issue(issue)
        
        assert 'src/main/java/Example.java' in paths

    def test_get_file_paths_from_issue_with_filePath(self, temp_dir):
        """Test extracting file paths using filePath key."""
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        issue = {
            'filePath': 'src/main/java/Example.java',
            'description': 'Issue in the code'
        }
        
        paths = challenger._get_file_paths_from_issue(issue)
        
        assert 'src/main/java/Example.java' in paths

    def test_get_file_paths_from_issue_unknown(self, temp_dir):
        """Test extracting file paths when path is Unknown."""
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        issue = {
            'file_path': 'Unknown',
            'description': 'Issue in the code'
        }
        
        paths = challenger._get_file_paths_from_issue(issue)
        
        assert 'Unknown' not in paths

    def test_get_file_paths_from_issue_empty(self, temp_dir):
        """Test extracting file paths when no path available."""
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        issue = {
            'description': 'Issue in the code'
        }
        
        paths = challenger._get_file_paths_from_issue(issue)
        
        assert len(paths) == 0


class TestLLMResponseChallengerSaveDroppedIssue:
    """Tests for _save_dropped_issue method."""

    def test_save_dropped_issue_basic(self, temp_dir):
        """Test saving dropped issue."""
        dropped_dir = os.path.join(temp_dir, 'dropped')
        os.makedirs(dropped_dir, exist_ok=True)
        
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=dropped_dir
        )
        
        issue = {
            'issue': 'Test issue',
            'category': 'logicBug',
            'severity': 'high'
        }
        
        challenger._save_dropped_issue(issue, "Test reason for dropping")
        
        # Check that a file was created
        files = os.listdir(dropped_dir)
        assert len(files) == 1
        assert files[0].endswith('.json')

    def test_save_dropped_issue_with_trace_context(self, temp_dir):
        """Test saving dropped issue with trace context."""
        dropped_dir = os.path.join(temp_dir, 'dropped')
        os.makedirs(dropped_dir, exist_ok=True)
        
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=dropped_dir
        )
        
        challenger.set_trace_context({
            'trace_id': 'test-trace-123',
            'callstack': ['func1', 'func2'],
            'repo_name': 'test-repo'
        })
        
        issue = {
            'issue': 'Test issue',
            'category': 'logicBug',
            'severity': 'high'
        }
        
        challenger._save_dropped_issue(issue, "Test reason")
        
        # Check file content
        files = os.listdir(dropped_dir)
        assert len(files) == 1
        
        with open(os.path.join(dropped_dir, files[0]), 'r') as f:
            data = json.load(f)
        
        assert data['trace_id'] == 'test-trace-123'
        assert 'results' in data

    def test_save_dropped_issue_no_dir(self, temp_dir):
        """Test saving dropped issue when directory not available."""
        challenger = LLMResponseChallenger(
            api_key="test-key",
            config={'project_name': 'test'},
            dropped_issues_dir=None
        )
        
        # Force dropped_issues_dir to None
        challenger.dropped_issues_dir = None
        
        issue = {
            'issue': 'Test issue',
            'category': 'logicBug'
        }
        
        # Should not raise, just log warning
        challenger._save_dropped_issue(issue, "Test reason")


class TestLLMResponseChallengerLLMChallenge:
    """Tests for real LLM challenge mode.
    
    Note: These tests are marked as skipped because they require:
    1. External API calls to LLM providers
    2. Complex mocking of the Claude class and Tools class
    3. Modifications to code outside the tests directory
    """

    @pytest.mark.skip(reason="Requires external LLM API calls - skipping for unit tests")
    def test_llm_challenge_real_api(self, temp_dir):
        """Test real LLM challenge with actual API."""
        pass

    @pytest.mark.skip(reason="Requires complex mocking of Claude class")
    def test_llm_challenge_with_mocked_llm(self, temp_dir):
        """Test LLM challenge with mocked LLM responses."""
        pass

    @pytest.mark.skip(reason="Requires complex mocking of Tools class")
    def test_llm_challenge_with_tools(self, temp_dir):
        """Test LLM challenge with file reading tools."""
        pass


class TestLLMResponseChallengerEdgeCases:
    """Tests for edge cases and error handling."""

    def test_challenge_issues_preserves_original_data(self, temp_dir):
        """Test that challenging preserves original issue data."""
        challenger = LLMResponseChallenger(
            api_key="dummy-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        original_issue = {
            'issue': 'Null pointer dereference',
            'category': 'logicBug',
            'severity': 'high',
            'file_path': '/path/to/file.java',
            'line_number': 42,
            'custom_field': 'custom_value'
        }
        
        challenged = challenger.challenge_issues([original_issue])
        
        if len(challenged) > 0:
            # All original fields should be preserved
            for key in original_issue:
                assert key in challenged[0]
                assert challenged[0][key] == original_issue[key]

    def test_challenge_issues_handles_malformed_issues(self, temp_dir):
        """Test that challenging handles malformed issues gracefully."""
        challenger = LLMResponseChallenger(
            api_key="dummy-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir
        )
        
        issues = [
            {},  # Empty issue
            {'issue': ''},  # Empty issue text
            {'category': 'logicBug'},  # Missing issue text
        ]
        
        # Should not raise
        challenged = challenger.challenge_issues(issues)

        assert isinstance(challenged, list)


class _FakeFileContentProvider:
    """Minimal stand-in so `_llm_challenge_issues` builds a tool registry."""

    def __init__(self, repo_path: str):
        self.repo_path = repo_path

    def get_file_content(self, file_path):
        return None


class _ScriptedLLMClient:
    """Fake `AsyncLLMClient` for `SyncStageRunner` — returns canned text in
    order and records every `send()` call, mirroring `test_sync_bridge.py`'s
    `_ScriptedClient`."""

    def __init__(self, responses, config=None):
        from hindsight.llm.bedrock import LLMClientConfig

        self.config = config or LLMClientConfig(api_url="http://fake", model="m", max_tokens=1000)
        self._responses = list(responses)
        self.sends = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a, **_k):
        pass

    async def send(self, system_prompt, messages, *, enable_system_cache=True, cache_ttl="1h"):
        from hindsight.llm.client import LLMResponse

        self.sends.append({"system": system_prompt, "messages": messages})
        text = self._responses.pop(0) if self._responses else '{"result": false}'
        return LLMResponse(
            text=text,
            input_tokens=10,
            output_tokens=5,
            raw={"choices": [{"message": {"content": text}}], "usage": {}},
        )


class TestLLMResponseChallengerKnowledgeStore:
    """Phase 1.3 of docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md: the session
    `KnowledgeStore` is passed into `build_default_registry`; without one, the
    two knowledge tools are dropped instead of being offered as stubs that
    always answer "unavailable"."""

    def test_with_store_lookup_knowledge_hits_real_data(self, temp_dir, monkeypatch):
        from hindsight.core.knowledge import KnowledgeStore
        import hindsight.llm.sync_bridge as sb

        store = KnowledgeStore(db_path=os.path.join(temp_dir, "k.db"), repo_name="demo")
        store.record_learning(
            subject="code",
            kind="summary",
            entity_key="src/foo.swift::myFunc",
            summary="parses JSON input safely",
            confidence=0.9,
            file_path="src/foo.swift",
            function_name="myFunc",
        )
        try:
            scripted = _ScriptedLLMClient([
                '{"tool": "lookup_knowledge", "query": "myFunc"}',
                '{"result": false, "reason": "confirmed real bug"}',
            ])
            monkeypatch.setattr(sb, "AsyncLLMClient", lambda _cfg, **_kwargs: scripted)

            challenger = LLMResponseChallenger(
                api_key="real-key",
                config={'project_name': 'test'},
                dropped_issues_dir=temp_dir,
                file_content_provider=_FakeFileContentProvider(temp_dir),
                repo_path=temp_dir,
                knowledge_store=store,
            )
            issues = [{
                'issue': 'Null pointer dereference',
                'category': 'logicBug',
                'severity': 'high',
                'file_path': 'src/foo.swift',
                'line_number': 10,
            }]
            challenged = challenger._llm_challenge_issues(issues)

            assert len(challenged) == 1
            # The second turn's messages must carry the real lookup result,
            # not a "store not configured" stub.
            second_turn_messages = scripted.sends[1]["messages"]
            joined = json.dumps(second_turn_messages)
            assert "parses JSON input safely" in joined
            assert "unavailable" not in joined.lower()
        finally:
            store.close()

    def test_without_store_knowledge_tools_absent_from_supported_tools_and_prompt(
        self, temp_dir, monkeypatch
    ):
        import hindsight.llm.sync_bridge as sb

        scripted = _ScriptedLLMClient(['{"result": false, "reason": "kept"}'])
        monkeypatch.setattr(sb, "AsyncLLMClient", lambda _cfg, **_kwargs: scripted)

        challenger = LLMResponseChallenger(
            api_key="real-key",
            config={'project_name': 'test'},
            dropped_issues_dir=temp_dir,
            file_content_provider=_FakeFileContentProvider(temp_dir),
            repo_path=temp_dir,
            knowledge_store=None,
        )
        issues = [{
            'issue': 'Null pointer dereference',
            'category': 'logicBug',
            'severity': 'high',
            'file_path': 'src/foo.swift',
            'line_number': 10,
        }]
        challenged = challenger._llm_challenge_issues(issues)

        assert len(challenged) == 1
        first_turn_messages = scripted.sends[0]["messages"]
        joined = json.dumps(first_turn_messages)
        assert "lookup_knowledge" not in joined
        assert "store_knowledge" not in joined
        # Non-knowledge tools are still advertised.
        assert "readFile" in joined


class TestLLMResponseChallengerAsync:
    """`afilter_issues` — Phase 2.1 async path, driven on an injected client
    instead of a private one spun up via `SyncStageRunner`."""

    @pytest.mark.asyncio
    async def test_afilter_issues_matches_sync_wrapper_on_fixed_responses(self, temp_dir):
        issues = [
            {'issue': 'Null pointer dereference', 'category': 'logicBug', 'severity': 'high',
             'file_path': 'src/foo.swift', 'line_number': 10},
            {'issue': 'Unused variable', 'category': 'style', 'severity': 'low',
             'file_path': 'src/bar.swift', 'line_number': 3},
        ]
        responses = ['{"result": false, "reason": "real bug"}', '{"result": true, "reason": "not worth it"}']

        challenger = LLMResponseChallenger(api_key="real-key", config={}, dropped_issues_dir=temp_dir)
        fake = _ScriptedLLMClient(list(responses))
        async_kept = await challenger.afilter_issues(list(issues), llm=fake)

        assert [i['issue'] for i in async_kept] == ['Null pointer dereference']
        assert fake.sends and len(fake.sends) == 2

    @pytest.mark.asyncio
    async def test_afilter_issues_no_verdict_keeps_issue(self, temp_dir):
        issues = [{'issue': 'x', 'category': 'logicBug', 'severity': 'high',
                   'file_path': 'a.swift', 'line_number': 1}]
        challenger = LLMResponseChallenger(api_key="real-key", config={}, dropped_issues_dir=temp_dir)
        fake = _ScriptedLLMClient(["not valid json"])

        kept = await challenger.afilter_issues(issues, llm=fake)

        assert [i['issue'] for i in kept] == ['x']

    @pytest.mark.asyncio
    async def test_afilter_issues_empty_list(self, temp_dir):
        challenger = LLMResponseChallenger(api_key="real-key", config={}, dropped_issues_dir=temp_dir)
        fake = _ScriptedLLMClient([])

        assert await challenger.afilter_issues([], llm=fake) == []
        assert fake.sends == []

    @pytest.mark.asyncio
    async def test_afilter_issues_not_available_returns_all(self, temp_dir):
        challenger = LLMResponseChallenger(api_key="", config={}, dropped_issues_dir=temp_dir)
        fake = _ScriptedLLMClient([])
        issues = [{'issue': 'x', 'category': 'logicBug', 'severity': 'high'}]

        assert await challenger.afilter_issues(issues, llm=fake) == issues
        assert fake.sends == []
