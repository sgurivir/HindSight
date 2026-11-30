# Data Flow Analyzer — Improvement Checklist

Review findings for the Data Flow Analyzer pipeline (`hindsight/analyzers/data_flow_analyzer.py`).
See [DATA_FLOW_ANALYZER.md](DATA_FLOW_ANALYZER.md) for the pipeline description.

**Summary:** The analyzer finds *call-graph reachability* from source to sink (Step 6), then relies on an
LLM (Step 7) to decide whether untrusted data actually flows along the path and whether it is
adequately validated. Buffer overflows are covered; buffer underruns and entitlement checks are only
partially covered.

---

## 1. Path Discovery Correctness (`hindsight/analyzers/path_discovery.py`)

- [x] **Allow a source to also be a sink.** `_bfs_paths_from_source()` skips `current == source`
      (line ~171), so a handler that parses input and calls `memcpy` inline is never a candidate flow.
      Record a zero-length flow (`path_length: 0`) when the source itself is a sink.
- [x] **Do not stop at the first sink.** The `continue` after recording a sink (line ~193) prevents
      discovery of deeper sinks (e.g. `source → logWrapper (sink) → copyHelper (sink)`). Record the
      flow and keep expanding callees, still bounded by `max_path_depth`.
- [x] **Model indirect edges.** Verify whether the AST call graph includes calls through blocks/closures,
      delegates, XPC/NSXPC exported interfaces, `dispatch_async`, and notifications. Flows through
      these edges are currently lost silently.
      *Result:* blocks/closures and function-pointer arguments are already covered by the AST walkers;
      `@selector` / `#selector` / `NSSelectorFromString` edges are now added by
      `hindsight/analyzers/data_flow/selector_edges.py`. Delegate/protocol → implementation and XPC
      client → exported-method edges remain unmodeled (they need type information in the AST walkers);
      see "Indirect calls" in [DATA_FLOW_ANALYZER.md](DATA_FLOW_ANALYZER.md).
- [x] **Track tainted parameters.** Step 4 emits a boolean `ext_input` per function. Extend it to record
      *which* parameter(s) carry untrusted data, and pass that into Step 7 so the LLM can follow the
      specific value along the path.

## 2. Flow Vulnerability Analysis (`hindsight/analyzers/flow_vulnerability_analyzer.py`)

- [x] **Fix result/cache key collisions.** Results and `vulnerability_cache.json` are keyed by
      `source|sink` (lines ~397 and ~431), but path discovery emits up to
      `PATH_DISCOVERY_MAX_PATHS_PER_PAIR` (3) paths per pair. Alternate paths overwrite each other and are
      skipped on reruns. Key by the full path (e.g. `"|".join(path)`).
- [x] **Include callers of the source.** The LLM only sees functions on the path, which starts at the
      source. Entitlement checks performed upstream (e.g. `listener:shouldAcceptNewConnection:`,
      connection setup) are invisible, causing false positives — or false negatives when only some
      connection paths are gated. Provide one level of callers / the connection-acceptance code.
- [x] **Require validation to be correct, not just present.** Add prompt guidance to check:
      - Bound correctness (`<` vs `<=`, signed vs unsigned comparison)
      - Validation occurs *before* use (not after)
      - The validated value is the same value used at the sink (no re-read / re-derivation)
      - A value validated for one purpose (e.g. index) is not reused for another (e.g. allocation size)
- [x] **Revisit false-negative bias.** "A single validation step anywhere may be sufficient" plus
      `confidence >= 0.7` suppresses real findings. Consider reporting lower-confidence findings with a
      `needs_review` flag instead of dropping them.

## 3. Coverage Limits (`hindsight/core/constants.py`, `data_flow_analyzer.py`)

- [x] **Revisit `FLOW_VULN_MAX_FLOWS_TO_ANALYZE` (200).** Up to 5000 candidates are generated but only the
      200 shortest are analyzed; longer paths through parsing layers are dropped silently. Log the number
      of skipped flows per sink category and/or prioritize by sink category severity, not just length.

## 4. CWE Catalog Additions (`hindsight/core/knowledge/cwe_catalog.yaml`)

### Buffer underruns and length handling

- [x] CWE-124 — Buffer Underwrite
- [x] CWE-127 — Buffer Under-read
- [x] CWE-130 — Improper Handling of Length Parameter Inconsistency (declared length ≠ actual payload)
- [x] CWE-131 — Incorrect Calculation of Buffer Size
- [x] CWE-170 — Improper Null Termination
- [x] CWE-805 — Buffer Access with Incorrect Length Value
- [x] CWE-806 — Buffer Access Using Size of Source Buffer

### Type safety

- [x] CWE-843 — Type Confusion (e.g. `xpc_dictionary_get_value` without `xpc_get_type` check;
      `NSXPCInterface` without `setClasses:` allowlist)

### Privilege and entitlement handling

- [x] Audit-token vs PID entry — caller identity checked via PID (`xpc_connection_get_pid`,
      `processIdentifier`) instead of audit token (PID reuse race). Currently only hinted at in CWE-940.
- [x] TOCTOU on caller identity — extend CWE-367 `data_flow_signal` to cover entitlement checks
      performed separately from the privileged action.
- [x] CWE-250 — Execution with Unnecessary Privileges
- [x] CWE-269 — Improper Privilege Management

### Swift coverage

- [x] Add `"swift"` to `languages` for memory-safety entries where applicable (CWE-120, 122, 125, 787) and
      add Swift-specific signals: `UnsafeMutableRawPointer`, `withUnsafeBytes`,
      `withUnsafeMutableBufferPointer`, `Data.copyBytes(to:count:)`, `UnsafeRawBufferPointer.load(fromByteOffset:as:)`
      with untrusted offsets/counts.

## 5. Documentation (`docs/DATA_FLOW_ANALYZER.md`)

- [x] Document **Step 7: Flow Vulnerability Analysis** (LLM + CWE tools), including
      `--no-cwe-analysis`, `flow_vuln_max_flows`, and output files `vulnerabilities.json`,
      `vulnerability_cache.json`, and `prompts_sent/`.
- [x] Update the pipeline overview ("six steps") and Output Files table to include Step 7.
