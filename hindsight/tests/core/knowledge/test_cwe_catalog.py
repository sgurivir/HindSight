"""Tests for the CWE catalog (cwe_catalog.yaml) loaded through CWEStore."""

from __future__ import annotations

import pytest

from hindsight.core.knowledge.cwe_store import CWEStore

REQUIRED_FIELDS = ("id", "name", "anti_pattern", "data_flow_signal", "severity", "languages")
VALID_SEVERITIES = {"critical", "high", "medium", "low"}
VALID_LANGUAGES = {"c", "cpp", "objc", "swift"}

NEW_CWE_IDS = [
    "CWE-124",
    "CWE-127",
    "CWE-130",
    "CWE-131",
    "CWE-170",
    "CWE-805",
    "CWE-806",
    "CWE-843",
    "CWE-250",
    "CWE-269",
    "CWE-290",
    "CWE-20",
    "CWE-478",
    "CWE-1287",
]

SWIFT_MEMORY_SAFETY_IDS = ["CWE-120", "CWE-122", "CWE-125", "CWE-787"]


@pytest.fixture(scope="module")
def store() -> CWEStore:
    return CWEStore()


@pytest.mark.parametrize("cwe_id", NEW_CWE_IDS)
def test_new_entries_are_loadable(store, cwe_id):
    entry = store.get_by_id(cwe_id)
    assert entry is not None, f"{cwe_id} missing from catalog"
    assert entry["id"] == cwe_id


@pytest.mark.parametrize("cwe_id", SWIFT_MEMORY_SAFETY_IDS)
def test_memory_safety_entries_cover_swift(store, cwe_id):
    entry = store.get_by_id(cwe_id)
    assert entry is not None
    assert "swift" in entry["languages"]


def test_pid_entry_is_found_by_search(store):
    results = store.search("xpc_connection_get_pid audit token", max_results=3)
    assert any(r["id"] == "CWE-290" for r in results)


def test_all_entries_are_well_formed(store):
    entries = store.get_all_entries()
    assert entries, "catalog is empty"
    for entry in entries:
        for field in REQUIRED_FIELDS:
            assert entry.get(field) not in (None, ""), f"{entry['id']} missing {field}"
        assert entry["severity"] in VALID_SEVERITIES, entry["id"]
        assert set(entry["languages"]) <= VALID_LANGUAGES, entry["id"]


def test_entry_ids_are_unique(store):
    ids = [entry["id"] for entry in store.get_all_entries()]
    duplicates = {cwe_id for cwe_id in ids if ids.count(cwe_id) > 1}
    assert not duplicates
