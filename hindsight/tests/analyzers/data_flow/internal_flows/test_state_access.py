"""Tests for state_access.py — Phase 2 orchestration of the per-language extractors."""

import hashlib

from hindsight.analyzers.data_flow.internal_flows.state_access import extract_state_accesses, summarize_accesses

OBJC_SOURCE = (
    "@implementation Cart\n"
    "\n"
    "- (void)addItem:(double)price {\n"
    "    self.total += price;\n"
    "}\n"
    "\n"
    "- (void)clear {\n"
    "    self.total = nil;\n"
    "}\n"
)

SWIFT_SOURCE = (
    "class Session {\n"
    "    var authToken: String?\n"
    "\n"
    "    func logout() {\n"
    "        self.authToken = nil\n"
    "    }\n"
    "\n"
    "    func send() {\n"
    "        let t = self.authToken!\n"
    "        print(t)\n"
    "    }\n"
    "}\n"
)


def _write(tmp_path, name, text):
    (tmp_path / name).write_text(text, encoding="utf-8")
    return name


def test_extracts_accesses_and_function_facts_for_objc(tmp_path):
    _write(tmp_path, "Cart.m", OBJC_SOURCE)
    call_graph_data = [{
        "file": "Cart.m",
        "functions": [
            {"function": "Cart::addItem:", "context": {"start": 3, "end": 5}, "functions_invoked": []},
            {"function": "Cart::clear", "context": {"start": 7, "end": 9}, "functions_invoked": []},
        ],
    }]

    index = extract_state_accesses(call_graph_data, str(tmp_path), lambda f, p: True)

    assert {(a.function, a.data_item, a.kind) for a in index.accesses} == {
        ("Cart::addItem:", "prop:Cart.total", "mutate"),
        ("Cart::clear", "prop:Cart.total", "write"),
    }
    assert set(index.functions) == {"Cart::addItem:", "Cart::clear"}
    facts = index.functions["Cart::addItem:"]
    assert facts.owning_class == "Cart"
    assert facts.file == "Cart.m"
    assert facts.start_line == 3 and facts.end_line == 5
    assert facts.language == "objc"
    body = "".join(OBJC_SOURCE.splitlines(keepends=True)[2:5])
    assert facts.body_hash == hashlib.sha256(body.encode("utf-8")).hexdigest()


def test_extracts_accesses_for_swift_including_nil_and_force_unwrap_flags(tmp_path):
    _write(tmp_path, "Session.swift", SWIFT_SOURCE)
    call_graph_data = [{
        "file": "Session.swift",
        "functions": [
            {"function": "Session::logout()", "context": {"start": 4, "end": 6}, "functions_invoked": []},
            {"function": "Session::send()", "context": {"start": 8, "end": 11}, "functions_invoked": []},
        ],
    }]

    index = extract_state_accesses(call_graph_data, str(tmp_path), lambda f, p: True)

    by_function = {a.function: a for a in index.accesses}
    assert by_function["Session::logout()"].data_item == "prop:Session.authToken"
    assert by_function["Session::logout()"].kind == "write"
    assert "nil_value" in by_function["Session::logout()"].flags
    assert by_function["Session::send()"].kind == "read"
    assert "force_unwrap" in by_function["Session::send()"].flags


def test_include_function_filter_excludes_functions(tmp_path):
    _write(tmp_path, "Cart.m", OBJC_SOURCE)
    call_graph_data = [{
        "file": "Cart.m",
        "functions": [
            {"function": "Cart::addItem:", "context": {"start": 3, "end": 5}, "functions_invoked": []},
            {"function": "Cart::clear", "context": {"start": 7, "end": 9}, "functions_invoked": []},
        ],
    }]

    index = extract_state_accesses(
        call_graph_data, str(tmp_path), lambda f, p: f != "Cart::clear"
    )

    assert set(index.functions) == {"Cart::addItem:"}
    assert all(a.function != "Cart::clear" for a in index.accesses)


def test_missing_file_is_skipped_without_error(tmp_path):
    call_graph_data = [{
        "file": "Missing.m",
        "functions": [{"function": "Cart::addItem:", "context": {"start": 1, "end": 2}, "functions_invoked": []}],
    }]

    index = extract_state_accesses(call_graph_data, str(tmp_path), lambda f, p: True)

    assert index.accesses == []
    assert index.functions == {}


def test_unsupported_language_gets_facts_but_no_accesses(tmp_path):
    _write(tmp_path, "tool.py", "class Cart:\n    def add_item(self, price):\n        self.total += price\n")
    call_graph_data = [{
        "file": "tool.py",
        "functions": [{"function": "Cart::add_item", "context": {"start": 2, "end": 3}, "functions_invoked": []}],
    }]

    index = extract_state_accesses(call_graph_data, str(tmp_path), lambda f, p: True)

    assert index.accesses == []
    assert "Cart::add_item" in index.functions
    assert index.functions["Cart::add_item"].language == "other"


def test_summarize_accesses_counts_by_kind_and_item_type(tmp_path):
    _write(tmp_path, "Cart.m", OBJC_SOURCE)
    call_graph_data = [{
        "file": "Cart.m",
        "functions": [
            {"function": "Cart::addItem:", "context": {"start": 3, "end": 5}, "functions_invoked": []},
            {"function": "Cart::clear", "context": {"start": 7, "end": 9}, "functions_invoked": []},
        ],
    }]

    index = extract_state_accesses(call_graph_data, str(tmp_path), lambda f, p: True)
    summary = summarize_accesses(index)

    assert summary == {"by_kind": {"mutate": 1, "write": 1}, "by_item_type": {"prop": 2}}


def test_key_constant_is_resolved_across_extraction(tmp_path):
    source = (
        'NSString *const kCartTotalKey = @"cartTotal";\n'
        "@implementation Cart\n"
        "- (void)save {\n"
        "    [[NSUserDefaults standardUserDefaults] setObject:@(self.total) forKey:kCartTotalKey];\n"
        "}\n"
    )
    _write(tmp_path, "Cart.m", source)
    call_graph_data = [{
        "file": "Cart.m",
        "functions": [{"function": "Cart::save", "context": {"start": 3, "end": 5}, "functions_invoked": []}],
    }]

    index = extract_state_accesses(call_graph_data, str(tmp_path), lambda f, p: True)

    defaults_accesses = [a for a in index.accesses if a.data_item.startswith("defaults:")]
    assert len(defaults_accesses) == 1
    assert defaults_accesses[0].data_item == "defaults:cartTotal"
