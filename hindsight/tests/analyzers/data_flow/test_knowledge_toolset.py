"""Tests for knowledge_toolset.py — the synchronous knowledge tools of the data flow LLM phases."""

import json

import pytest

from hindsight.analyzers.data_flow.knowledge_toolset import KnowledgeToolset, open_knowledge_store
from hindsight.analyzers.data_flow.internal_flows.internal_flow_navigation import InternalFlowNavigationServer
from hindsight.core.lang_util.call_graph_util import CallGraph


@pytest.fixture
def store(tmp_path):
    s = open_knowledge_store(str(tmp_path), "demo")
    yield s
    s.close()


def test_store_then_lookup_uses_the_code_subject(store):
    tools = KnowledgeToolset(store)

    stored = json.loads(tools.execute_tool("store_knowledge", {
        "entity_key": "App/Cart.m::Cart::setTotal:", "function_name": "Cart::setTotal:",
        "file_path": "App/Cart.m", "summary": "Stores nil in total when the cart is empty.",
        "behavior": "LINE 40: total = nil when items is empty.",
    }))
    hits = json.loads(tools.execute_tool("lookup_knowledge", {"query": "Cart::setTotal:"}))

    assert stored["ok"] is True
    assert [hit["summary"] for hit in hits] == ["Stores nil in total when the cart is empty."]
    # Shared with the code analyzer: the same rows are visible under subject "code".
    assert store.lookup("code", "setTotal")


def test_missing_store_returns_an_error():
    assert json.loads(KnowledgeToolset(None).execute_tool("lookup_knowledge", {"query": "x"}))["ok"] is False


def test_errors_are_returned_to_the_llm(store):
    result = json.loads(KnowledgeToolset(store).execute_tool("store_knowledge", {"summary": "no key"}))
    assert result == {"ok": False, "error": "entity_key and summary are required"}


def test_open_knowledge_store_returns_none_when_it_cannot_open(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    assert open_knowledge_store(str(blocker), "demo") is None


class _FakeGraph:
    functions = {}
    items = {}


def test_internal_flow_navigation_offers_and_routes_knowledge_tools(store, tmp_path):
    navigation = InternalFlowNavigationServer(
        repo_path=str(tmp_path), call_graph_data=[], call_graph=CallGraph(),
        data_flow_graph=_FakeGraph(), contracts={}, knowledge=KnowledgeToolset(store),
    )

    assert "lookup_knowledge" in navigation.get_tool_descriptions()
    assert json.loads(navigation.execute_tool("lookup_knowledge", {"query": "nothing"})) == []
    assert "Unknown tool" in navigation.execute_tool("no_such_tool", {})
