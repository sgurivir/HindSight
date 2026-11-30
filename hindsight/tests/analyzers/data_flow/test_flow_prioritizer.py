"""Tests for flow_prioritizer.py — ordering and capping of Step 7 candidate flows."""

from hindsight.analyzers.data_flow.flow_prioritizer import prioritize_flows


def _flow(category, length):
    return {"sink_category": category, "path_length": length}


def test_orders_by_category_severity_then_length():
    flows = [
        _flow("network_output", 1),
        _flow("memory_operation", 5),
        _flow("file_system_write", 2),
        _flow("memory_operation", 2),
        _flow("custom_category", 0),
    ]

    selected, skipped = prioritize_flows(flows, max_flows=10)

    assert [(f["sink_category"], f["path_length"]) for f in selected] == [
        ("memory_operation", 2),
        ("memory_operation", 5),
        ("file_system_write", 2),
        ("network_output", 1),
        ("custom_category", 0),
    ]
    assert skipped == {}


def test_counts_skipped_flows_per_category():
    flows = [_flow("memory_operation", 1)] + [_flow("network_output", n) for n in range(3)] + [
        _flow("logging_with_user_data", 1)
    ]

    selected, skipped = prioritize_flows(flows, max_flows=2)

    assert len(selected) == 2
    assert selected[0]["sink_category"] == "memory_operation"
    assert skipped == {"network_output": 2, "logging_with_user_data": 1}
