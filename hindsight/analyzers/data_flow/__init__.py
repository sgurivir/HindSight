"""
Focused helpers for the Data Flow Analyzer pipeline (`data_flow_analyzer.py`).

- `selector_edges`: adds call graph edges for `@selector` / `#selector` references.
- `flow_prioritizer`: chooses which candidate flows Step 7 analyzes.
- `external_input_prompts`: loads and fills the Step 4 prompt templates.
- `flow_vulnerability_prompts`: loads and fills the Step 7 prompt templates.
- `vulnerability_report_writer`: writes the HTML report of the Step 7 findings.
- `cli_args`: the command-line argument parser.
- `analysis_filters`: the include/exclude directory and file filters, and the record of them.
- `reproduction_steps`: normalizes the reproduction steps of an issue.
- `knowledge_toolset`: `lookup_knowledge` / `store_knowledge` for the LLM phases.
"""
