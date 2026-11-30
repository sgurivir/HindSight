## Call Tree for Analysis

**Root function**: `{root_function}` in `{root_file}`
**Nodes in tree**: {node_count}

The JSON below contains the entire call tree to analyze. Line numbers in `source` fields are original source-file line numbers — cite them directly. Nodes without a `source` field are stubs — fetch them with `getFileContentByLines` if you need their body to confirm a defect. Each node's `data_types` lists the types it references, with definition sites (`locations[*].file`, `start_line`, `end_line`) and inline `code` for small types.

```json
{tree_json}
```

Analyze the tree using the cross-function reporting rubric in the system prompt. Return ONLY a JSON array of issue objects, starting with `[` and ending with `]`. If no defects meet the rubric, return exactly `[]`.