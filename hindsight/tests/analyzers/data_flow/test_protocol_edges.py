"""Tests for protocol_edges.py — call graph edges for protocol dispatch and XPC proxies."""

from hindsight.analyzers.data_flow.protocol_edges import (
    add_protocol_edges,
    objc_message_sends,
    swift_calls,
)
from hindsight.core.lang_util.call_graph_util import CallGraph


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _graph(*nodes, edges=()):
    graph = CallGraph()
    for node in nodes:
        graph.add_node(node)
    for caller, callee in edges:
        graph.add_edge(caller, callee)
    return graph


def _entry(file_name, function, start, end):
    return {"file": file_name, "functions": [{"function": function, "context": {"start": start, "end": end}}]}


OBJC_HEADER = """\
@protocol MessageDelegate <NSObject>
- (void)didReceive:(id)message fromID:(NSString *)sender;
@optional
- (void)description;
@end

@protocol Unrelated;   // forward declaration must not swallow the next @end

@interface Handler : NSObject <MessageDelegate>
@end
@interface Logger : NSObject
@end
@interface Logger (Delegate) <MessageDelegate>
@end
@interface Bystander : NSObject
@end
"""

OBJC_CALLER = """\
- (void)deliver:(id)msg {
    // [self.delegate ignored:msg] in a comment
    [self.delegate didReceive:msg fromID:[msg senderID]];
    [self didReceive:msg fromID:@"x"];
}
"""


class TestObjCMessageSends:

    def test_nested_and_multi_keyword_sends(self):
        sends = objc_message_sends("[[conn remoteObjectProxy] registerWith:req reply:^(id r) { [r done]; }];")
        assert ("conn", "remoteObjectProxy") in sends
        assert ("conn.remoteObjectProxy", "registerWith:reply:") in sends
        assert ("r", "done") in sends

    def test_ignores_comments_strings_and_subscripts(self):
        body = '// [a commented]\nNSString *s = @"[b inString]"; x = arr[i]; [c real:1];'
        assert objc_message_sends(body) == [("c", "real:")]

    def test_cast_receiver(self):
        assert objc_message_sends("[(Foo *)obj run:x with:y];") == [("(Foo *)obj", "run:with:")]


class TestSwiftCalls:

    def test_labels_and_receivers(self):
        calls = swift_calls("delegate?.didReceive(msg, from: id)\nself.process(x)\nhelper()")
        assert ("delegate", "didReceive(_:from:)") in calls
        assert ("self", "process(_:)") in calls
        assert ("", "helper()") in calls


class TestAddProtocolEdges:

    def test_objc_protocol_dispatch_reaches_conformers(self, tmp_path):
        _write(tmp_path, "Delegate.h", OBJC_HEADER)
        _write(tmp_path, "Sender.m", OBJC_CALLER)
        graph = _graph("Sender::deliver:", "Handler::didReceive:fromID:", "Logger::didReceive:fromID:",
                       "Bystander::didReceive:fromID:", "Sender::didReceive:fromID:")

        added = add_protocol_edges(graph, [_entry("Sender.m", "Sender::deliver:", 1, 5)], str(tmp_path))

        # Category conformance counts; non-conformers, `self` sends and stop selectors do not
        assert graph.get_outgoing_edges("Sender::deliver:") == {
            "Handler::didReceive:fromID:", "Logger::didReceive:fromID:"
        }
        assert added == 2

    def test_skips_call_site_resolved_to_concrete_class(self, tmp_path):
        _write(tmp_path, "Delegate.h", OBJC_HEADER)
        _write(tmp_path, "Sender.m", OBJC_CALLER)
        graph = _graph("Handler::didReceive:fromID:", "Logger::didReceive:fromID:",
                       edges=[("Sender::deliver:", "Handler::didReceive:fromID:")])

        added = add_protocol_edges(graph, [_entry("Sender.m", "Sender::deliver:", 1, 5)], str(tmp_path))

        assert added == 0
        assert graph.get_outgoing_edges("Sender::deliver:") == {"Handler::didReceive:fromID:"}

    def test_call_resolved_to_protocol_declaration_is_expanded(self, tmp_path):
        _write(tmp_path, "Delegate.h", OBJC_HEADER)
        _write(tmp_path, "Sender.m", OBJC_CALLER)
        graph = _graph("Handler::didReceive:fromID:", "Logger::didReceive:fromID:",
                       edges=[("Sender::deliver:", "MessageDelegate::didReceive:fromID:")])

        add_protocol_edges(graph, [_entry("Sender.m", "Sender::deliver:", 1, 5)], str(tmp_path))

        assert graph.get_outgoing_edges("Sender::deliver:") == {
            "MessageDelegate::didReceive:fromID:", "Handler::didReceive:fromID:", "Logger::didReceive:fromID:"
        }

    def test_xpc_proxy_reaches_exported_implementation(self, tmp_path, caplog):
        _write(tmp_path, "Shared/IDSXPCRegistration.h",
               "@protocol IDSXPCRegistration\n- (void)registerWith:(id)req reply:(void (^)(id))reply;\n@end\n")
        _write(tmp_path, "Daemon/IDSDXPCRegistration.m",
               "@implementation IDSDXPCRegistration <IDSXPCRegistration>\n"
               "- (void)registerWith:(id)req reply:(void (^)(id))reply {}\n@end\n")
        _write(tmp_path, "Client/Client.m",
               "- (void)go {\n"
               "    NSXPCInterface *i = [NSXPCInterface interfaceWithProtocol:@protocol(IDSXPCRegistration)];\n"
               "    [[self.conn remoteObjectProxy] registerWith:req reply:^(id r) {}];\n"
               "}\n")
        graph = _graph("Client::go", "IDSDXPCRegistration::registerWith:reply:")

        with caplog.at_level("INFO"):
            added = add_protocol_edges(graph, [_entry("Client/Client.m", "Client::go", 1, 4)], str(tmp_path))

        assert added == 1
        assert graph.get_outgoing_edges("Client::go") == {"IDSDXPCRegistration::registerWith:reply:"}
        assert "0 protocol-dispatch and 1 XPC edges" in caplog.text

    def test_swift_protocol_dispatch(self, tmp_path):
        _write(tmp_path, "Service.swift",
               "protocol Listener: AnyObject {\n    func didReceive(_ msg: Data, from id: String)\n}\n"
               "final class AuditListener: NSObject, Listener {\n"
               "    func didReceive(_ msg: Data, from id: String) {}\n}\n"
               "extension Outer.Nested: Listener {}\n"
               "class Service {\n    func deliver() {\n        listener?.didReceive(data, from: sender)\n    }\n}\n")
        graph = _graph("Service::deliver()", "AuditListener::didReceive(_:from:)",
                       "Outer::Nested::didReceive(_:from:)", "Other::didReceive(_:from:)")

        add_protocol_edges(graph, [_entry("Service.swift", "Service::deliver()", 9, 11)], str(tmp_path))

        assert graph.get_outgoing_edges("Service::deliver()") == {
            "AuditListener::didReceive(_:from:)", "Outer::Nested::didReceive(_:from:)"
        }

    def test_fan_out_cap_skips_call_site(self, tmp_path):
        conformers = "".join(f"@interface Impl{i} <MessageDelegate>\n@end\n" for i in range(3))
        _write(tmp_path, "Delegate.h", OBJC_HEADER + conformers)
        _write(tmp_path, "Sender.m", OBJC_CALLER)
        nodes = [f"Impl{i}::didReceive:fromID:" for i in range(3)] + ["Handler::didReceive:fromID:"]
        graph = _graph("Sender::deliver:", *nodes)

        added = add_protocol_edges(graph, [_entry("Sender.m", "Sender::deliver:", 1, 5)], str(tmp_path),
                                   fan_out_cap=3)

        assert added == 0
        assert graph.get_outgoing_edges("Sender::deliver:") == set()

    def test_no_protocols_adds_nothing(self, tmp_path):
        _write(tmp_path, "Sender.m", OBJC_CALLER)
        graph = _graph("Sender::deliver:")
        assert add_protocol_edges(graph, [_entry("Sender.m", "Sender::deliver:", 1, 5)], str(tmp_path)) == 0


class TestInternalFlowsUseProtocolEdges:
    """The internal-flows call graph gets the same selector + protocol edges as Step 6."""

    def test_settings_read_fan_out_key(self):
        from hindsight.analyzers.data_flow.internal_flows.pipeline import InternalFlowSettings
        from hindsight.core.constants import PROTOCOL_EDGES_MAX_FAN_OUT

        assert InternalFlowSettings.from_config({}, 1).protocol_edges_max_fan_out == PROTOCOL_EDGES_MAX_FAN_OUT
        assert InternalFlowSettings.from_config({"protocol_edges_max_fan_out": 5}, 1).protocol_edges_max_fan_out == 5

    def test_build_call_graph_adds_protocol_edges(self, tmp_path):
        import asyncio
        from hindsight.analyzers.data_flow.internal_flows.pipeline import (
            InternalFlowPipeline, InternalFlowSettings,
        )

        _write(tmp_path, "Delegate.h", OBJC_HEADER)
        _write(tmp_path, "Sender.m", OBJC_CALLER)
        _write(tmp_path, "Handler.m", "- (void)didReceive:(id)m fromID:(id)s {\n}\n")
        call_graph_data = [
            _entry("Sender.m", "Sender::deliver:", 1, 5),
            _entry("Handler.m", "Handler::didReceive:fromID:", 1, 2),
        ]
        pipeline = InternalFlowPipeline(
            repo_path=str(tmp_path), project_name="t", call_graph_data=call_graph_data,
            data_flow_dir=str(tmp_path / "df"), reports_dir=str(tmp_path / "reports"),
            settings=InternalFlowSettings(max_workers=1), include_function=lambda *_: True,
            open_llm=None,
        )

        graph = asyncio.run(pipeline._build_call_graph())

        assert graph.get_outgoing_edges("Sender::deliver:") == {"Handler::didReceive:fromID:"}
