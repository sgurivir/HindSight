## Diff Call Tree for Analysis

**Root (highest modified function in this chain)**: `{root_function}` in `{root_file}`
**Nodes in tree**: {node_count}
**Changed files in commit**: {n_changed_files}

The JSON below contains the call tree (with diff-marked source) and the diff context. Lines beginning with `+ ` were added, `- ` were removed, `  ` are unchanged context. Cite original source line numbers in your output. Nodes without a `source` field are stubs — fetch them with `getFileContentByLines` if you need their body to confirm a defect. Each node's `data_types` lists the types it references, with definition sites (`locations[*].file`, `start_line`, `end_line`) and inline `code` for small types.

```json
{bundle_json}
```

Apply the diff-mode rubric (defect must be on a changed line OR reached by changed code, AND must affect an in-tree caller). Return ONLY a JSON array of issue objects. If nothing qualifies, return exactly `[]`.