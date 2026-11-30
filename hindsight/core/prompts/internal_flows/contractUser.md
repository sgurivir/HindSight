Write a contract for this function: `{function}`

**File**: {file}
**Callers**: {callers}
**Callees**: {callees}

**State accesses already found for this function:**
{state_accesses}

Steps:
1. Read the function body with `get_function_body`.
2. Check the state accesses above against the code. Use `get_item_writers` or `get_item_readers` if you need to see every function that touches one of these items.
3. Look at the parameters, the return paths, the error handling, the threading, and the side effects (persistence, notifications, UI updates).
4. Answer as specified in the system prompt.
