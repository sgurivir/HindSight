"""Tests for the logic-bug catalog (logic_bug_catalog.yaml) loaded through LogicBugCatalog."""

import json

import pytest

from hindsight.core.knowledge.logic_bug_catalog import LogicBugCatalog

EXPECTED_CATEGORY_IDS = {
    "contract_mismatch",
    "inconsistent_handling",
    "lost_data",
    "stale_state",
    "lossy_conversion",
    "ordering",
    "concurrency",
    "boundaries",
    "asymmetric_round_trip",
    "unhandled_values",
}


@pytest.fixture(scope="module")
def catalog() -> LogicBugCatalog:
    return LogicBugCatalog()


def test_all_categories_present(catalog):
    assert set(catalog.category_ids) == EXPECTED_CATEGORY_IDS


def test_categories_are_well_formed(catalog):
    for entry in catalog.list_categories():
        assert entry["id"] in EXPECTED_CATEGORY_IDS
        assert entry["name"]
        assert entry["description"]


def test_get_category_returns_examples_and_look_for(catalog):
    entry = catalog.get_category("contract_mismatch")
    assert entry is not None
    assert entry["id"] == "contract_mismatch"
    assert entry["examples"]
    assert entry["look_for"]


def test_get_category_unknown_id_returns_none(catalog):
    assert catalog.get_category("not_a_real_category") is None


def test_search_finds_relevant_category(catalog):
    results = catalog.search("nil force-unwrap", max_results=3)
    assert any(r["id"] == "contract_mismatch" for r in results)


def test_search_empty_query_returns_nothing(catalog):
    assert catalog.search("", max_results=5) == []


# --- Tool dispatch -----------------------------------------------------------------------


def test_tool_names_match_execute_tool_dispatch(catalog):
    assert catalog.TOOL_NAMES == {
        "list_logic_bug_categories",
        "get_logic_bug_category",
        "search_logic_bugs",
    }
    for tool_name in catalog.TOOL_NAMES:
        result = catalog.execute_tool(tool_name, {})
        assert json.loads(result) is not None  # no exception, valid JSON


def test_execute_tool_list_categories(catalog):
    result = json.loads(catalog.execute_tool("list_logic_bug_categories", {}))
    assert {entry["id"] for entry in result} == EXPECTED_CATEGORY_IDS


def test_execute_tool_get_category(catalog):
    result = json.loads(catalog.execute_tool("get_logic_bug_category", {"id": "boundaries"}))
    assert result["id"] == "boundaries"


def test_execute_tool_get_unknown_category_reports_error(catalog):
    result = json.loads(catalog.execute_tool("get_logic_bug_category", {"id": "nope"}))
    assert "error" in result


def test_execute_tool_search(catalog):
    result = json.loads(catalog.execute_tool("search_logic_bugs", {"query": "timezone rounding"}))
    assert any(r["id"] == "lossy_conversion" for r in result)


def test_execute_tool_unknown_tool_reports_error(catalog):
    result = json.loads(catalog.execute_tool("not_a_tool", {}))
    assert "error" in result


def test_get_tool_descriptions_mentions_all_tools(catalog):
    description = catalog.get_tool_descriptions()
    for tool_name in catalog.TOOL_NAMES:
        assert tool_name in description


def test_category_ids_are_unique(catalog):
    ids = catalog.category_ids
    assert len(ids) == len(set(ids))
