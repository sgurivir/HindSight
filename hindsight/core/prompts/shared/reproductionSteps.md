### Reproduction steps

Give each issue a `reproduction_steps` list. The steps are the sequence of events that makes the issue happen, in order. An engineer must be able to follow them to reproduce the issue.

- Start with the entry point: the user action, the incoming message, the call, or the app state that starts the flow.
- Add one step for each function or code block that moves the data closer to the failure.
- End with the step where the wrong outcome happens.
- Write each `step` as one short sentence. Name the value and what happens to it.
- Give `file`, `start_line`, and `end_line` for the code that does the step. Use the line range of the statements, not of the full function.
- Give `function` when the step happens in one function.
- Leave `file`, `start_line`, and `end_line` out when a step happens outside the code, for example a user action.
- Use only file paths and line numbers that you read with the code tools. Do not guess line numbers.

Example:

```json
"reproduction_steps": [
  {"step": "The user opens the cart while it is empty."},
  {"step": "setTotal: stores nil in total because the item list is empty.", "function": "Cart::setTotal:", "file": "App/Cart.m", "start_line": 38, "end_line": 41},
  {"step": "display force-unwraps total and the app crashes.", "function": "Cart::display", "file": "App/Cart.m", "start_line": 60, "end_line": 60}
]
```
