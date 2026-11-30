"""Tests for key_constants.py — resolving named key constants to their literal values."""

from hindsight.analyzers.data_flow.internal_flows.key_constants import (
    resolve_key_constants,
    resolve_key_expression,
)


def _write(tmp_path, name, text):
    (tmp_path / name).write_text(text, encoding="utf-8")


def test_resolves_swift_static_let(tmp_path):
    _write(tmp_path, "Session.swift", 'class Session {\n    static let sessionTokenKey = "sessionToken"\n}\n')
    data = [{"file": "Session.swift", "functions": []}]

    constants = resolve_key_constants(data, str(tmp_path))

    assert constants == {"sessionTokenKey": "sessionToken"}


def test_resolves_objc_const_string(tmp_path):
    _write(tmp_path, "Cart.m", 'NSString *const kCartTotalKey = @"cartTotal";\n')
    data = [{"file": "Cart.m", "functions": []}]

    constants = resolve_key_constants(data, str(tmp_path))

    assert constants == {"kCartTotalKey": "cartTotal"}


def test_resolves_c_define(tmp_path):
    _write(tmp_path, "Constants.h", '#define kSessionExpiredNotification @"SessionExpiredNotif"\n')
    data = [{"file": "Constants.h", "functions": []}]

    constants = resolve_key_constants(data, str(tmp_path))

    assert constants == {"kSessionExpiredNotification": "SessionExpiredNotif"}


def test_first_definition_wins_on_duplicate_names(tmp_path):
    _write(tmp_path, "A.m", 'NSString *const kFoo = @"first";\n')
    _write(tmp_path, "B.m", 'NSString *const kFoo = @"second";\n')
    data = [{"file": "A.m", "functions": []}, {"file": "B.m", "functions": []}]

    constants = resolve_key_constants(data, str(tmp_path))

    assert constants["kFoo"] == "first"


def test_missing_file_is_skipped(tmp_path):
    data = [{"file": "Missing.m", "functions": []}]

    assert resolve_key_constants(data, str(tmp_path)) == {}


def test_resolve_key_expression_unquotes_string_literals():
    assert resolve_key_expression('@"cartTotal"', {}) == "cartTotal"
    assert resolve_key_expression('"cartTotal"', {}) == "cartTotal"


def test_resolve_key_expression_looks_up_qualified_identifier():
    constants = {"sessionTokenKey": "sessionToken"}
    assert resolve_key_expression("Session.sessionTokenKey", constants) == "sessionToken"
    assert resolve_key_expression(".sessionTokenKey", constants) == "sessionToken"


def test_resolve_key_expression_falls_back_to_bare_name_when_unknown():
    assert resolve_key_expression("SomeUnknownConstant", {}) == "SomeUnknownConstant"
