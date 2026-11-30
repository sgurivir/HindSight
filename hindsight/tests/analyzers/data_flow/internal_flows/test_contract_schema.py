"""Tests for contract_schema.py — validate_contract and normalize_contract."""

from hindsight.analyzers.data_flow.internal_flows.contract_schema import (
    validate_contract,
    normalize_contract,
)


def _valid_contract() -> dict:
    return {
        "function": "Cart::addItem:",
        "parameters": [
            {
                "name": "item",
                "can_be_nil": False,
                "valid_range": "",
                "units": "",
                "format": "",
                "sentinel_values": [],
                "assumptions": [],
            }
        ],
        "returns": {
            "can_be_nil": None,
            "valid_range": "",
            "units": "",
            "format": "",
            "sentinel_values": [],
            "assumptions": [],
            "on_error": "",
        },
        "state_writes": [
            {
                "data_item": "prop:Cart.total",
                "value_shape": "",
                "can_be_nil": False,
                "units": "",
                "format": "",
                "conditions": "",
            }
        ],
        "state_reads": [
            {
                "data_item": "prop:Cart.items",
                "assumes": ["non-nil"],
                "assumes_non_nil": True,
                "units": "",
                "format": "",
            }
        ],
        "error_behavior": "none",
        "threading": "main queue",
        "side_effects": ["persistence"],
    }


def test_valid_contract_has_no_errors():
    assert validate_contract(_valid_contract()) == []


def test_minimal_contract_with_defaults_is_valid():
    minimal = {
        "function": "Cart::addItem:",
        "parameters": [],
        "returns": {},
        "state_writes": [],
        "state_reads": [],
        "error_behavior": "none",
        "threading": "",
        "side_effects": [],
    }
    assert validate_contract(minimal) == []


def test_non_dict_is_invalid():
    assert validate_contract("not a dict") != []
    assert validate_contract(None) != []
    assert validate_contract([]) != []


def test_missing_function_name_is_invalid():
    contract = _valid_contract()
    contract["function"] = ""
    errors = validate_contract(contract)
    assert any("function" in e for e in errors)


def test_bad_can_be_nil_is_invalid():
    contract = _valid_contract()
    contract["parameters"][0]["can_be_nil"] = "maybe"
    errors = validate_contract(contract)
    assert any("can_be_nil" in e for e in errors)


def test_bad_error_behavior_is_invalid():
    contract = _valid_contract()
    contract["error_behavior"] = "sometimes"
    errors = validate_contract(contract)
    assert any("error_behavior" in e for e in errors)


def test_sentinel_values_may_be_strings_or_numbers():
    contract = _valid_contract()
    contract["parameters"][0]["sentinel_values"] = ["nil", -1]
    contract["returns"]["sentinel_values"] = [0, 0.5]
    assert validate_contract(contract) == []


def test_sentinel_values_reject_other_types():
    contract = _valid_contract()
    contract["parameters"][0]["sentinel_values"] = [{"value": 1}, True]
    errors = validate_contract(contract)
    assert any("sentinel_values" in e for e in errors)


def test_state_write_requires_data_item():
    contract = _valid_contract()
    contract["state_writes"][0]["data_item"] = ""
    errors = validate_contract(contract)
    assert any("data_item" in e for e in errors)


def test_state_read_assumes_non_nil_must_be_bool_or_null():
    contract = _valid_contract()
    contract["state_reads"][0]["assumes_non_nil"] = "yes"
    errors = validate_contract(contract)
    assert any("assumes_non_nil" in e for e in errors)


def test_state_read_assumes_non_nil_may_be_null():
    """LLMs answer `null` when they cannot tell; rejecting it made the contract fail on every run."""
    contract = _valid_contract()
    contract["state_reads"][0]["assumes_non_nil"] = None
    assert validate_contract(contract) == []


def test_parameters_must_be_a_list():
    contract = _valid_contract()
    contract["parameters"] = {"name": "item"}
    errors = validate_contract(contract)
    assert any("parameters" in e for e in errors)


def test_normalize_contract_fills_missing_optional_fields():
    sparse = {
        "parameters": [{"name": "item"}],
        "state_writes": [{"data_item": "prop:Cart.total"}],
        "state_reads": [{"data_item": "prop:Cart.items"}],
        "error_behavior": "returns_nil",
    }

    normalized = normalize_contract(sparse, "Cart::addItem:")

    assert validate_contract(normalized) == []
    assert normalized["function"] == "Cart::addItem:"
    assert normalized["parameters"][0]["can_be_nil"] is None
    assert normalized["parameters"][0]["sentinel_values"] == []
    assert normalized["returns"]["can_be_nil"] is None
    assert normalized["state_writes"][0]["units"] == ""
    assert normalized["state_reads"][0]["assumes_non_nil"] is False
    assert normalized["side_effects"] == []
