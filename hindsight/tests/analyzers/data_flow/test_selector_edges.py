"""Tests for selector_edges.py — call graph edges for @selector / #selector references."""

from hindsight.analyzers.data_flow.selector_edges import add_selector_edges, find_selector_references
from hindsight.core.lang_util.call_graph_util import CallGraph


def _write(tmp_path, name, text):
    (tmp_path / name).write_text(text, encoding="utf-8")


def test_find_selector_references_normalizes_names():
    body = (
        "[center addObserver:self selector:@selector(handleNote:) name:n object:nil];\n"
        "button.addTarget(self, action: #selector(Foo.tapped(_:)), for: .touchUpInside)\n"
        "let s = #selector(getter: Foo.title)\n"
        "SEL x = NSSelectorFromString(@\"process:\");\n"
    )
    assert find_selector_references(body) == {"handleNote:", "tapped(_:)", "title", "process:"}


def test_objc_selector_adds_edge(tmp_path):
    _write(tmp_path, "Server.m", "- (void)setup {\n  [self performSelector:@selector(handle:) withObject:x];\n}\n")
    graph = CallGraph()
    graph.add_node("Server::setup")
    graph.add_node("Server::handle:")
    data = [{"file": "Server.m", "functions": [{"function": "Server::setup", "context": {"start": 1, "end": 3}}]}]

    added = add_selector_edges(graph, data, str(tmp_path))

    assert added == 1
    assert graph.get_outgoing_edges("Server::setup") == {"Server::handle:"}


def test_swift_selector_without_arguments_matches_overloads(tmp_path):
    _write(tmp_path, "View.swift", "func setup() {\n  timer = Timer(target: self, selector: #selector(refresh))\n}\n")
    graph = CallGraph()
    graph.add_node("View::setup()")
    graph.add_node("View::refresh()")
    graph.add_node("View::refresh(_:)")
    graph.add_node("View::refreshAll()")
    data = [{"file": "View.swift", "functions": [{"function": "View::setup()", "context": {"start": 1, "end": 3}}]}]

    add_selector_edges(graph, data, str(tmp_path))

    assert graph.get_outgoing_edges("View::setup()") == {"View::refresh()", "View::refresh(_:)"}


def test_missing_file_and_self_reference_add_no_edges(tmp_path):
    _write(tmp_path, "A.m", "- (void)loop {\n  [self performSelector:@selector(loop)];\n}\n")
    graph = CallGraph()
    graph.add_node("A::loop")
    data = [
        {"file": "A.m", "functions": [{"function": "A::loop", "context": {"start": 1, "end": 3}}]},
        {"file": "Missing.m", "functions": [{"function": "B::run", "context": {"start": 1, "end": 2}}]},
    ]

    assert add_selector_edges(graph, data, str(tmp_path)) == 0
