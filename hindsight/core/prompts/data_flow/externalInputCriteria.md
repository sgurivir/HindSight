External input sources include:
- User input (UI fields, command-line arguments, stdin)
- Network data (HTTP requests, WebSocket messages, RPC calls, API responses from external services)
- File system data read from user-controlled paths
- Inter-process communication from untrusted processes
- Environment variables that can be user-controlled
- Database fields that store user-provided data (indirect external input)

A function accepts external input if:
1. It DIRECTLY receives external input as a parameter (e.g. request handler, delegate callback with user data)
2. It DIRECTLY reads from an external source (e.g. reads a network socket, reads stdin)

A function does NOT accept external input if:
- It only processes data passed from internal callers where the data was already validated
- It is a pure computation function with no I/O
- Its parameters are all internal/trusted values

## PRIORITY GUIDANCE

Focus on HIGH-PRIORITY external inputs that represent real attack surfaces. Deprioritize (classify as ext_input=false) inputs that are framework-constrained and carry no attacker-controlled content.

### HIGH PRIORITY — classify as ext_input=true:
- Network response/request handlers (attacker-controlled server or client data)
- URL scheme / deep link / universal link handlers (attacker-crafted URLs)
- File/document import handlers (attacker-crafted file content)
- Clipboard/pasteboard reads (cross-app data injection)
- Deserialization of complex objects from persistence (type confusion, code execution)
- IPC/XPC/RPC boundaries (privilege escalation vectors), including the methods of an NSXPC exported interface and XPC event handlers
- Push notification payload handlers (server-controlled content)
- Free-form text input that flows into queries, URLs, commands, or file paths (injection)
- WebView/JavaScript bridge callbacks (web-to-native attacks)
- Voice assistant / intent handlers with parameters (crafted invocations)
- Share extension / app extension input contexts (untrusted app data)
- Activity continuation / handoff payloads (crafted activity data)

### LOW PRIORITY — classify as ext_input=false (deprioritize):
- Framework-constrained UI callbacks with no user content:
  - Selection callbacks where the index/position is bounded by the framework (e.g. list/table row selection, tab selection, page indices)
  - Toggle/switch callbacks that only carry a boolean value
  - Segment controls that only carry a bounded integer index
  - Slider/stepper callbacks with bounded numeric range
- Lifecycle callbacks with no meaningful parameters (app launch, view appear, layout passes)
- Internal notification/event observer callbacks within the same process
- Gesture recognizers that carry only position/state (no user-supplied content)
- Pure UI configuration/layout methods receiving internal model data
- Simple reads of primitive types (Bool, Int, bounded enum) from app-managed local storage

### KEY DISTINCTION:
The critical question is: "Can an attacker control the CONTENT flowing through this input?" A bounded index selected from a list the app itself populates is not attacker-controlled. A URL opened from an external source IS attacker-controlled. Focus on content, not on whether a human triggered the action.

## TAINTED PARAMETERS

When a function accepts external input, name exactly which values carry the untrusted content:
- For a parameter, use the parameter name as written in the source (e.g. `request`, `data`, `length`). In Objective-C, use the argument variable name, not the selector label.
- For data the function reads directly, name the variable that receives it and its origin (e.g. `buffer (from recv)`, `message (from xpc_dictionary_get_value)`).
- List a parameter only if an attacker can control its content. Do not list framework-bounded values.
- When `ext_input` is false, `tainted_parameters` is an empty array.
