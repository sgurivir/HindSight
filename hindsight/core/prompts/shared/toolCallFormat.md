### Tool call format

Write each tool call as one JSON object in a fenced `json` code block. Use this structure:

```json
{"tool": "tool_name", "parameter": "value", "reason": "Why you need this call"}
```

- Put the tool name in the `"tool"` key. The system does not run calls that use other keys, such as `"name"` and `"parameters"`.
- Put the parameters at the top level, next to `"tool"`. Do not put them inside a `"parameters"` object.
- Give a `"reason"` for each call.
- Put each call in its own code block. You can make more than one call in a response.
