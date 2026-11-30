### Knowledge store

The knowledge store keeps general technical knowledge about this project between runs. Examples are function contracts, file roles, and rules that apply across many functions (threading, ownership, lifecycle, order of operations). All analyzers share the store.

Before you read source code that you do not already understand:

1. Call `lookup_knowledge` with a function name, a file path, or a short topic phrase. One query searches the summary, `entity_key`, `function_name`, and `file_path` fields.
2. If the result is current, use the stored summary. Do not read the source for that item.
3. If the result is stale (its `checksum` changed), use it only as a hint. Read the current source to confirm it.
4. If the result is empty (`[]`), read the source.

After you understand a function, or after you confirm a rule that applies across functions:

5. Call `store_knowledge` with a summary of one or two sentences. If it helps, add a `behavior` note that names line numbers.
   - Use `kind="summary"` for what one function or file does. Use `entity_key="<file_path>::<function_name>"` for a function and `entity_key="<file_path>"` for a file.
   - Use `kind="invariant"` for a rule that applies across functions. Use a short descriptive `entity_key`.

Store only general technical knowledge. Do not store issues. Issues go in your JSON output. If you do not store what you learned, each later analysis must do the same work again.
