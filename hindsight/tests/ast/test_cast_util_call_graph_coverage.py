"""
Regression tests for the call graph coverage bugs in docs/DATA_FLOW_CALL_GRAPH_COVERAGE_BUGS.md.

- Bug 1a: clang errors (e.g. missing headers) are reported instead of silently dropping edges.
- Bug 1b: functions with no recorded outgoing calls still appear in the nested call graph.
- Bug 1 fix 4: the body walk descends past cursors whose kind cannot be read.
- Bug 2: ObjC category / class-extension methods keep their class prefix.

The libclang tests parse small self-contained ObjC files with -fno-modules so they do not
depend on an SDK.
"""

import json
import logging
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

project_root = Path(__file__).parent.parent.parent.parent
sys.path.insert(0, str(project_root))

from clang import cindex

from hindsight.core.lang_util import cast_util
from hindsight.core.lang_util.cast_util import (
    CASTUtil,
    _process_single_file_for_call_graph,
    _process_single_file_for_constants_usage,
    _process_single_file_for_data_type_usage,
    _process_single_file_for_functions,
    log_clang_diagnostics_summary,
    warn_if_objc_without_sdk,
)
from hindsight.core.lang_util.swift_ast_util import SwiftASTUtil


CATEGORY_SOURCE = """\
__attribute__((objc_root_class))
@interface Monitor
- (void)publicUpdate;
@end

@interface Monitor ()            // class extension
- (void)_privateUpdate;
@end

@interface Monitor (Helpers)     // named category
- (void)categoryHelper;
@end

@implementation Monitor
- (void)publicUpdate {
    [self _privateUpdate];
    [self categoryHelper];
}
- (void)_privateUpdate {}
@end

@implementation Monitor (Helpers)
- (void)categoryHelper {
    [self _privateUpdate];
}
@end
"""

MISSING_HEADER_SOURCE = """\
#import <DoesNotExist/DoesNotExist.h>

__attribute__((objc_root_class))
@interface Handler
- (void)handleRequest:(id)request;
- (void)process:(id)request;
@end

@implementation Handler
- (void)handleRequest:(id)request {
    ExternalVerifier *v = [ExternalVerifier sharedVerifier];
    [v verify:request];
    [self process:request];
}
- (void)process:(id)request {}
@end
"""

CLANG_ARGS = ["-fno-modules"]

USAGE_SOURCE = """\
typedef struct Payload { int len; } Payload;
enum { kLimit = 3 };

__attribute__((objc_root_class))
@interface Monitor
- (void)publicUpdate:(Payload)p;
@end

@interface Monitor (Helpers)
- (int)categoryHelper:(Payload)p;
@end

@implementation Monitor
- (void)publicUpdate:(Payload)p { int x = kLimit; (void)x; }
@end

@implementation Monitor (Helpers)
- (int)categoryHelper:(Payload)p { return p.len + kLimit; }
@end
"""


def _libclang_available():
    try:
        cindex.Index.create()
        return True
    except Exception:
        return False


requires_libclang = pytest.mark.skipif(not _libclang_available(), reason="libclang not available")


@pytest.fixture
def objc_repo(tmp_path):
    (tmp_path / "Monitor.m").write_text(CATEGORY_SOURCE)
    (tmp_path / "Handler.m").write_text(MISSING_HEADER_SOURCE)
    return tmp_path


def _call_graph_worker(repo, name):
    return _process_single_file_for_call_graph(
        (str(repo / name), str(repo), CLANG_ARGS, [], False, None)
    )


@requires_libclang
class TestObjCCategoryNaming:
    """Bug 2: category / extension methods are named after the extended class."""

    def test_worker_callees_keep_class_prefix(self, objc_repo):
        edges = _call_graph_worker(objc_repo, "Monitor.m")["edges"]
        assert sorted(edges["Monitor::publicUpdate"]) == [
            "Monitor::_privateUpdate", "Monitor::categoryHelper"
        ]

    def test_worker_category_impl_definition_keeps_class_prefix(self, objc_repo):
        edges = _call_graph_worker(objc_repo, "Monitor.m")["edges"]
        assert edges.get("Monitor::categoryHelper") == ["Monitor::_privateUpdate"]
        assert "categoryHelper" not in edges

    def test_function_registry_worker_names_category_methods(self, objc_repo):
        result = _process_single_file_for_functions(
            (str(objc_repo / "Monitor.m"), str(objc_repo), CLANG_ARGS, [])
        )
        names = set(result["registry"])
        assert {"Monitor::publicUpdate", "Monitor::_privateUpdate", "Monitor::categoryHelper"} <= names
        assert "categoryHelper" not in names

    def test_serial_path_matches_worker(self, objc_repo):
        graph = CASTUtil._build_forward_call_graph_single_pass(
            objc_repo, [objc_repo / "Monitor.m"], CLANG_ARGS, []
        )
        assert graph["Monitor::publicUpdate"] == ["Monitor::_privateUpdate", "Monitor::categoryHelper"]
        assert graph["Monitor::categoryHelper"] == ["Monitor::_privateUpdate"]


@requires_libclang
class TestUsageWorkerNaming:
    """Data type / constants usage keys must match the function registry for ObjC methods."""

    @pytest.fixture
    def usage_file(self, tmp_path):
        path = tmp_path / "Usage.m"
        path.write_text(USAGE_SOURCE)
        return tmp_path, path

    def _registry_names(self, repo, path):
        return set(_process_single_file_for_functions((str(path), str(repo), CLANG_ARGS, []))["registry"])

    def test_data_type_usage_keys_match_registry(self, usage_file):
        repo, path = usage_file
        usage = _process_single_file_for_data_type_usage(
            (str(path), str(repo), CLANG_ARGS, [], ["Payload"])
        )["usage"]
        assert usage == {"Monitor::publicUpdate:": ["Payload"], "Monitor::categoryHelper:": ["Payload"]}
        assert set(usage) <= self._registry_names(repo, path)

    def test_constants_usage_keys_match_registry(self, usage_file):
        repo, path = usage_file
        usage = _process_single_file_for_constants_usage((str(path), str(repo), CLANG_ARGS, []))["usage"]
        assert usage == {"Monitor::publicUpdate:": {"kLimit": 3}, "Monitor::categoryHelper:": {"kLimit": 3}}
        assert set(usage) <= self._registry_names(repo, path)

    def test_nested_graph_attaches_usage_to_objc_methods(self, usage_file, tmp_path):
        repo, path = usage_file
        registry = _process_single_file_for_functions((str(path), str(repo), CLANG_ARGS, []))["registry"]
        definitions_map = {name: {tuple(rec) for rec in recs} for name, recs in registry.items()}
        data_types = _process_single_file_for_data_type_usage(
            (str(path), str(repo), CLANG_ARGS, [], ["Payload"]))["usage"]
        constants = _process_single_file_for_constants_usage((str(path), str(repo), CLANG_ARGS, []))["usage"]
        out = tmp_path / "graph.json"
        CASTUtil.build_nested_call_graph(definitions_map, {}, 1, str(out),
                                         data_type_usage=data_types, constants_usage=constants)

        _, entry = _functions_by_name(out)["Monitor::categoryHelper:"]
        assert entry["data_types_used"] == ["Payload"]
        assert entry["constants_used"] == {"kLimit": 3}


@requires_libclang
class TestClangDiagnosticsReported:
    """Bug 1a: header failures are visible in worker results and the run summary."""

    def test_worker_reports_missing_header(self, objc_repo):
        result = _call_graph_worker(objc_repo, "Handler.m")
        # Not an 'error': partial edges are still merged
        assert "error" not in result
        assert result["clang_error_count"] >= 1
        assert result["clang_fatal_count"] >= 1
        assert any("DoesNotExist.h" in msg for msg in result["clang_errors"])
        assert result["edge_count"] == 1
        assert result["rel_file"] == "Handler.m"
        assert result["parse_seconds"] >= 0

    def test_clean_file_has_no_errors(self, objc_repo):
        result = _call_graph_worker(objc_repo, "Monitor.m")
        assert result["clang_error_count"] == 0
        assert result["clang_errors"] == []

    def test_serial_path_logs_summary(self, objc_repo, caplog):
        with caplog.at_level(logging.INFO):
            CASTUtil._build_forward_call_graph_single_pass(
                objc_repo, [objc_repo / "Handler.m", objc_repo / "Monitor.m"], CLANG_ARGS, []
            )
        assert "Call graph clang summary: 1/2 files with errors" in caplog.text
        assert "Handler.m: 1 errors (1 fatal)" in caplog.text


class TestClangDiagnosticsSummary:

    def _report(self, name, errors, edges=0):
        return {"rel_file": name, "clang_error_count": errors, "clang_fatal_count": errors,
                "clang_errors": [f"{name}:1: boom"] if errors else [], "edge_count": edges,
                "parse_seconds": 0.5}

    def test_warns_above_threshold(self, caplog):
        reports = [self._report("a.m", 2), self._report("b.m", 0, edges=3)]
        with caplog.at_level(logging.INFO):
            log_clang_diagnostics_summary(reports, "Call graph")
        assert "1/2 files with errors (1 with fatal errors, 1 of them with zero edges)" in caplog.text
        assert any(r.levelno == logging.WARNING and "50% of files had clang errors" in r.message
                   for r in caplog.records)

    def test_no_warning_below_threshold(self, caplog):
        reports = [self._report(f"f{i}.m", 0, edges=1) for i in range(20)] + [self._report("bad.m", 1)]
        with caplog.at_level(logging.INFO):
            log_clang_diagnostics_summary(reports, "Call graph")
        assert not any(r.levelno == logging.WARNING for r in caplog.records)

    def test_empty_reports_log_nothing(self, caplog):
        with caplog.at_level(logging.INFO):
            log_clang_diagnostics_summary([], "Call graph")
        assert caplog.text == ""


class TestSdkWarning:

    @pytest.fixture(autouse=True)
    def reset_warning(self):
        cast_util._sdk_warning_emitted = False
        yield
        cast_util._sdk_warning_emitted = False

    def _warnings(self, caplog):
        return [r for r in caplog.records if r.levelno == logging.WARNING and "-isysroot" in r.message]

    def test_warns_for_objc_without_sysroot(self, caplog):
        warn_if_objc_without_sdk([Path("a.m"), Path("b.c")], ["-I/inc"])
        assert len(self._warnings(caplog)) == 1

    def test_warns_only_once(self, caplog):
        warn_if_objc_without_sdk([Path("a.mm")], [])
        warn_if_objc_without_sdk([Path("a.mm")], [])
        assert len(self._warnings(caplog)) == 1

    @pytest.mark.parametrize("args", [
        ["-isysroot", "/sdk"],
        ["-isysroot/sdk"],
        ["--sysroot=/sdk"],
    ])
    def test_no_warning_with_sysroot(self, caplog, args):
        warn_if_objc_without_sdk([Path("a.m")], args)
        assert self._warnings(caplog) == []

    def test_no_warning_without_objc(self, caplog):
        warn_if_objc_without_sdk([Path("a.cpp"), Path("b.c")], [])
        assert self._warnings(caplog) == []


@requires_libclang
class TestBodyWalkRobustness:
    """Bug 1 fix 4: an unreadable cursor kind inside a body must not drop its subtree."""

    @pytest.fixture
    def compound_kind_raises(self):
        """Make COMPOUND_STMT cursors raise ValueError, like a kind unknown to the bindings."""
        original = cindex.Cursor.kind

        def kind(cursor):
            value = original.fget(cursor)
            if value == cindex.CursorKind.COMPOUND_STMT:
                raise ValueError("Unknown template argument kind 431")
            return value

        with patch.object(cindex.Cursor, "kind", property(kind)):
            yield

    def test_worker_descends_past_unreadable_cursor(self, objc_repo, compound_kind_raises):
        edges = _call_graph_worker(objc_repo, "Monitor.m")["edges"]
        assert sorted(edges.get("Monitor::publicUpdate", [])) == [
            "Monitor::_privateUpdate", "Monitor::categoryHelper"
        ]

    def test_serial_path_descends_past_unreadable_cursor(self, objc_repo, compound_kind_raises):
        graph = CASTUtil._build_forward_call_graph_single_pass(
            objc_repo, [objc_repo / "Monitor.m"], CLANG_ARGS, []
        )
        assert graph.get("Monitor::publicUpdate") == ["Monitor::_privateUpdate", "Monitor::categoryHelper"]


def _functions_by_name(out_path):
    with open(out_path) as f:
        result = json.load(f)
    return {fn["function"]: (entry["file"], fn) for entry in result for fn in entry["functions"]}


class TestNestedCallGraphEmitsAllDefinitions:
    """Bug 1b: every defined function is a node, including ones with no outgoing calls."""

    def test_clang_emits_functions_without_calls(self, tmp_path):
        definitions_map = {
            "Handler::handleRequest:": {("src/Handler.m", 10, 20, 0, 100)},  # entry point, no resolved calls
            "Handler::process:": {("src/Handler.m", 22, 30, 0, 100)},
            "main": {("src/main.c", 1, 5, 0, 50)},
        }
        adjacency = {"main": ["Handler::process:"]}
        out = tmp_path / "graph.json"
        CASTUtil.build_nested_call_graph(definitions_map, adjacency, 1, str(out))

        functions = _functions_by_name(out)
        assert set(functions) == {"Handler::handleRequest:", "Handler::process:", "main"}
        file_name, entry = functions["Handler::handleRequest:"]
        assert file_name == "src/Handler.m"
        assert entry["context"] == {"start": 10, "end": 20}
        assert entry["functions_invoked"] == []

    def test_clang_does_not_duplicate_signature_variants(self, tmp_path):
        definitions_map = {"foo": {("a.cpp", 1, 3, 0, 10)}, "bar": {("a.cpp", 5, 7, 0, 10)}}
        adjacency = {"foo(int)": ["bar"]}
        out = tmp_path / "graph.json"
        CASTUtil.build_nested_call_graph(definitions_map, adjacency, 1, str(out))
        with open(out) as f:
            names = [fn["function"] for entry in json.load(f) for fn in entry["functions"]]
        assert sorted(names) == ["bar", "foo"]

    def test_clang_suffix_lookup_for_usage_maps(self, tmp_path):
        definitions_map = {"run": {("a.cpp", 1, 3, 0, 10)}}
        out = tmp_path / "graph.json"
        CASTUtil.build_nested_call_graph(
            definitions_map, {}, 1, str(out),
            data_type_usage={"ns::other": ["X"], "ns::Runner::run()": ["Config"]},
            constants_usage={"ns::Runner::run": {"LIMIT": 3}},
        )
        _, entry = _functions_by_name(out)["run"]
        assert entry["data_types_used"] == ["Config"]
        assert entry["constants_used"] == {"LIMIT": 3}

    def test_swift_emits_functions_without_calls(self, tmp_path):
        definitions_map = {
            "Service::handle(_:)": {("Service.swift", 3, 9)},
            "Service::helper()": {("Service.swift", 11, 14)},
        }
        out = tmp_path / "swift_graph.json"
        SwiftASTUtil.generate_nested_call_graph(definitions_map, {}, 1, out)

        functions = _functions_by_name(out)
        assert set(functions) == {"Service::handle(_:)", "Service::helper()"}
        assert functions["Service::helper()"][1]["context"] == {"start": 11, "end": 14}
