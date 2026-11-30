Available knowledge store tools:

1. lookup_knowledge: Full-text search of what earlier analyses learned (function summaries, invariants).
   ```json {"tool": "lookup_knowledge", "query": "<function name, file path or topic words>", "max_results": 5}```

2. store_knowledge: Store one general fact about a function, file or cross-function rule. Never store an issue.
   ```json {"tool": "store_knowledge", "kind": "summary", "entity_key": "<file_path>::<function_name>", "function_name": "<function_name>", "file_path": "<file_path>", "summary": "<one or two sentences>", "behavior": "LINE 42: <line-anchored detail>", "confidence": 0.9}```
