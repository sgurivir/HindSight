# Issue Prose Readability Plan

**Status:** ✅ COMPLETE — all 7 prompt files updated, `<br>` instructions removed, verification green
**Scope:** Rewrite the per-field prose guidance for `issue` / `description` / `suggestion` in the prompts used by `code_analyzer`, `git_simple_diff_analyzer`, and `trace_analyzer`, so the wording the LLM generates is simpler to read.
**Out of scope:** No schema change, no new fields, no Python logic, no second LLM pass. The set of findings, their severity, their locations, and their category are untouched.
**Prior art:** `~/src/defragAI` — `defragai/contract/verdict.py` and the "HOW TO WRITE IT UP" block in `defragai/llm_reasoning/agent_reasoning/block_analyzer.py`.
**Last updated:** 2026-09-03

---

## Guiding principle

**Same content, shorter sentences.** This is a readability change, not a content-reduction change. Every fact the current prompts ask for is still asked for. The sentence budgets go *up* (1–3 sentences → 3–5 short sentences) precisely because the sentences get shorter — the same material, delivered in more and smaller pieces.

Two things are explicitly **not** being adopted from defragAI:

1. **No "anchored to one `file:line`".** A real issue may span a line range, several call sites, or two functions in different files. The guidance says to cite as many places as the issue actually spans.
2. **No new `context` field.** defragAI carries a separate reference-free "what this code is for" field. Here that sentence is folded into `issue` (one sentence) and reprised as the opening clause of `description`.

---

## Why this is needed

### 1. `code_analyzer` currently sends two contradictory schemas in one request

Stage 4b is assembled in `PromptBuilder.build_analysis_from_context_prompt` (`hindsight/core/prompts/prompt_builder.py:988`):

- **system prompt** = `analysisProcess.md`, which says
  `"description": "string — concise explanation in 1–3 sentences: the defect, the trigger condition, and the impact…"`
- **user prompt** = context bundle + `outputRequirements.md`, which embeds `outputSchema.json`, which says
  `"description": "Detailed explanation of the problem"`

The vaguer instruction arrives **last**. Any improvement written into `analysisProcess.md` alone is undercut by the copy in `outputSchema.json`.

### 2. The three analyzers disagree with each other

| Prompt | `description` guidance today |
|---|---|
| `analysisProcess.md` | "concise explanation in 1–3 sentences: the defect, the trigger condition, and the impact" |
| `diffAnalysisProcess.md` | "concise explanation in 1–3 sentences: which added/changed line introduced the issue…" |
| `traceAnalysisProcess.md` | "detailed explanation of why this is a performance problem…" — **no cap at all** |
| `callTreeAnalysisProcess.md` | "concrete explanation: what the callee does wrong…" — no cap |
| `diffCallTreeAnalysisProcess.md` | "what the change broke, how the caller is affected, with specific lines" — no cap |
| `outputSchema.json` | "Detailed explanation of the problem" |

`suggestion` has no length guidance anywhere. `issue` says "brief one-sentence summary" but never says *who it has to be readable by*.

### 3. Nothing tells the model who it is writing for

This is the single highest-leverage line in defragAI's Layer 1 and it has no equivalent here. The existing `OUTPUT LANGUAGE RULE` sections come closest — they say "write as a human code reviewer would" — but they constrain *vocabulary*, not *audience* or *sentence length*.

---

## Reference: what is being ported, and from where

Three passages in defragAI, all Layer 1 (prompt-only, no extra model call):

**a. The field-level audience rule** — `defragai/contract/verdict.py:139-141`:

> "One sentence an engineer who has never opened this file can follow: what this code is for and when it runs. No file names, no line numbers, no symbols, no figures — plain English only."

**b. The "HOW TO WRITE IT UP" block** — `defragai/llm_reasoning/agent_reasoning/block_analyzer.py:1025-1045`. This is the most transferable piece:

> "The trees are how you found this; they are not how you report it. Someone who has never opened this file has to be able to act on what you write, and four things get in the way of that:
> - **Cite code, not frames.** … A framework or system symbol is a step you passed through, not somewhere anyone can change: name one only as a consequence ("builds a new date formatter on every call"), never as a location to look at.
> - **Do not narrate the stack.** "A fans into B which bottoms out in C" is a trace read back. Say what the code does and where the cost lands.
> - **Say what the code is for.** One plain sentence — what this function does and when it runs — before anything about allocation.
> - **Explain a term the first time you use it.** Prefer "creates a new date-formatting object every time" to "ICU/CFString churn", and "reads and decodes every file on disk to find one" to "O(n) enumerate-and-decode scan"."

**c. The sentence budgets** — `defragai/contract/verdict.py:144-175`: one sentence for the problem, "3-4 sentences in this order: …" for the description, "2-5 sentences" plus the trade-off for the recommendation.

---

## The shared `OUTPUT LANGUAGE RULE` block

Four of the five process prompts already end with an `## OUTPUT LANGUAGE RULE` section. Its existing content — "no internal pipeline vocabulary" — is **preserved as bullet 4**. The section is replaced by:

```markdown
## OUTPUT LANGUAGE RULE

Write for an engineer who joined the team last month. They are competent, they
have thirty seconds, and they have never opened this file. If a sentence only
makes sense to someone who already knows this code, it has failed.

Four things get in the way of that:

- **One idea per sentence.** Prefer a full stop to a semicolon, a comma splice,
  or a subordinate clause. A sentence the reader has to go back over is the
  thing this rule exists to prevent. Short sentences are why the budgets below
  are 3–5 and not 1–3 — say the same things, in more and smaller pieces.
- **Explain a term the first time you use it**, in three or four words. Not
  "ICU/CFString churn" but "repeatedly builds date-formatting objects". Not
  "O(n) enumerate-and-decode scan" but "reads and decodes every file on disk to
  find one".
- **Lead with the conclusion.** Say what is wrong, then why. Do not build up to
  it, and do not open with "the analysis shows" or "it is worth noting".
- **Name the code, not the machinery.** Refer only to source code, file paths,
  function names and line numbers. Never use internal pipeline vocabulary —
  "context bundle", "stage", "collection", "tree node", "stub", "propagation
  chain" — inside `issue`, `description` or `suggestion`.

**Cite as many places as the issue actually spans.** A single line, a range, or
several sites across different files are all correct. Cite the places that
carry the defect — not every line you read to find it.
```

The final paragraph is the deliberate divergence from defragAI, which caps citations at three and anchors on one location.

---

## File-by-file changes

Seven files. All are prompt assets. No Python.

### 1. `hindsight/core/prompts/analysisProcess.md` — code_analyzer

**1a. `### Output Schema (per issue)` (lines 199–214) — replace three values:**

```diff
-  "issue": "string — brief one-sentence summary of the issue",
-  "description": "string — concise explanation in 1–3 sentences: the defect, the trigger condition, and the impact. No restated code, no preamble, no rephrasing of the `issue` field.",
-  "suggestion": "string — specific, actionable fix recommendation",
+  "issue": "string — one sentence an engineer who has never opened this file can follow: what the code does, and what is wrong with it. Plain English, no jargon, no filler.",
+  "description": "string — 3-5 SHORT sentences in this order: what this code is for and when it runs; the defect; the condition that triggers it; the impact when it does. One idea per sentence. Name the lines, variables and files involved — a range or several sites is fine. No restated code, no preamble, no rephrasing of the `issue` field.",
+  "suggestion": "string — the concrete change to make, naming the file and function. Say what the fix costs or what could break. 2-4 short sentences.",
```

**1b. `### Response Rules` (lines 216–224) — replace the last two bullets:**

```diff
-- Descriptions must be concrete — cite the specific line, variable, or condition involved.
-- Suggestions must be actionable — describe the fix, not just "fix this".
+- Descriptions must be concrete — cite the specific lines, variables, or conditions involved. Cite every place the issue spans, not just the first.
+- Suggestions must be actionable — describe the fix, not just "fix this".
+- Short sentences. One idea each. See OUTPUT LANGUAGE RULE at the end of this prompt.
```

**1c. `### Example Responses` (line 230) — rewrite the worked example.** An example that violates the budget beats the instruction that states it.

Current:

```json
[{"...","issue":"Off-by-one in loop bound causes last element to be skipped","description":"The loop on line 142 uses `count - 1` as the upper bound, skipping the final element of the array in every call. This causes silent data loss when the input has one or more elements.","suggestion":"Change `i < count - 1` to `i < count` on line 142.","...}]
```

Replacement (same defect, same line numbers, more and shorter sentences):

```json
[{"file_path":"src/core/processor.swift","file_name":"processor.swift","function_name":"DataProcessor.process","line_number":"142","severity":"high","issue":"The processing loop stops one element early, so the last item of every input array is silently dropped","description":"`DataProcessor.process` walks the input array and writes each element to the output buffer. The loop on line 142 stops at `count - 1`. The last element is never written. This happens on every call with a non-empty array. Callers get a silently truncated result and nothing reports the missing element.","suggestion":"Change `i < count - 1` to `i < count` on line 142. Callers that had adapted to the truncated output will now see one more element, so check the two call sites in `Pipeline.swift` before landing this.","category":"logicBug","issueType":"logicBug"}]
```

**1d. `## OUTPUT LANGUAGE RULE` (lines 248–250) — replace with the shared block above.**

---

### 2. `hindsight/core/prompts/diffAnalysisProcess.md` — git_simple_diff_analyzer

**2a. `### Output Schema (per issue)` (lines 217–232) — replace three values:**

```diff
-  "issue": "string — brief one-sentence summary of the issue",
-  "description": "string — concise explanation in 1–3 sentences: which added/changed line introduced the issue, the trigger condition, and the impact. No restated code, no preamble, no rephrasing of the `issue` field.",
-  "suggestion": "string — specific, actionable fix recommendation",
+  "issue": "string — one sentence an engineer who has never opened this file can follow: what the changed code does, and what is wrong with it. Plain English, no jargon, no filler.",
+  "description": "string — 3-5 SHORT sentences in this order: what this code is for and when it runs; which added or changed line introduced the defect; the condition that triggers it; the impact when it does. One idea per sentence. Name the `+` lines and variables involved — a range or several sites is fine. No restated code, no preamble, no rephrasing of the `issue` field.",
+  "suggestion": "string — the concrete change to make, naming the file and function. Say what the fix costs or what could break. 2-4 short sentences.",
```

**2b. `### Response Rules` (lines 234–243) — same two-bullet treatment as 1b, keeping the `+`-line wording:**

```diff
-- Descriptions must be concrete — cite the specific `+` line, variable, or condition involved.
+- Descriptions must be concrete — cite the specific `+` lines, variables, or conditions involved. Cite every place the issue spans, not just the first.
+- Short sentences. One idea each. See OUTPUT LANGUAGE RULE at the end of this prompt.
```

**2c. `### Example Responses` (line 249) — rewrite to 3–5 short sentences, same defect and line numbers:**

```json
[{"file_path":"src/core/processor.swift","file_name":"processor.swift","function_name":"DataProcessor.flush","line_number":"87","severity":"high","issue":"A new line resets the write offset inside the loop, so every entry after the first overwrites the one before it","description":"`DataProcessor.flush` writes each queued entry into a shared output buffer. Line 87, added in this diff, sets `offset = 0` inside the loop body. The offset is therefore never advanced. Every iteration after the first writes over the same memory region. All entries except the first are silently corrupted.","suggestion":"Move the `offset` initialisation to before the loop. Accumulate it with `offset += entry.size` at the end of each iteration. This changes nothing for single-entry flushes, so existing tests that only cover one entry will not catch a regression here.","category":"logicBug","issueType":"logicBug"}]
```

**2d. `## OUTPUT LANGUAGE RULE` (lines 267–269) — replace with the shared block.**

---

### 3. `hindsight/core/prompts/traceAnalysisProcess.md` — trace_analyzer

This is the weakest of the three today and the one that gains most. It is also the only one where defragAI's "do not narrate the stack" rule applies literally.

**3a. `### Issue Object Schema` (lines 249–268) — replace three values:**

```diff
-    "issue": "brief one-sentence summary of the performance problem",
-    "description": "detailed explanation of why this is a performance problem, what conditions trigger it, and what the impact is",
-    "suggestion": "specific, actionable fix recommendation with file names and line numbers"
+    "issue": "one sentence an engineer who has never opened this file can follow: what the function does, and what is slow about it. Plain English, no jargon, no filler.",
+    "description": "3-5 SHORT sentences in this order: what this code is for and when it runs; why it is a performance problem; the conditions that trigger it; the impact, with the trace evidence that shows it. One idea per sentence. Name the lines and functions involved — a range or several sites is fine. Do NOT narrate the callstack: 'A calls B which bottoms out in C' is the trace read back, not an explanation of it. Say what the code does and where the cost lands.",
+    "suggestion": "the concrete change to make, naming the file and the line numbers. Say what the fix costs or what could break. 2-4 short sentences."
```

**3b. `### Required Fields` (lines 275–290) — bring the three prose entries in line with 3a:**

```diff
-- `issue`: Brief one-sentence summary of the problem
-- `description`: Detailed explanation including conditions that trigger it and impact
-- `suggestion`: Specific, actionable fix recommendation with file names and line numbers
+- `issue`: One sentence a reader who has never opened this file can follow
+- `description`: 3-5 short sentences — purpose, problem, trigger, impact with trace evidence
+- `suggestion`: 2-4 short sentences — the change, with file names and line numbers, and what it costs
```

**3c. `### Worked Example` (line 272) — rewrite. Every figure is preserved:**

Current description:

> "Lines 87-104 iterate over every sample and re-scan the full buffer for each one, turning aggregation into O(n²). The trace shows this call accounts for ~62% of the parent's CPU time; at the observed sample rate (n≈4k/batch) it amplifies latency by ~10× versus a single pass."

Replacement:

```json
[{"severity":"high","analysisType":"function_optimization","file":"DataProcessor.swift","file_path":"src/core/DataProcessor.swift","functionName":"DataProcessor.aggregate","line":"87-104","issue":"Totalling the samples re-scans the whole buffer once per sample, which dominates this trace","category":"performance","issueType":"performance","description":"`DataProcessor.aggregate` totals sensor samples at the end of each batch. Lines 87-104 loop over every sample and re-scan the whole buffer for each one. That makes the work grow with the square of the batch size. The trace shows this call taking about 62% of its parent's CPU time. At the observed batch size of roughly 4,000 samples, it costs about 10x a single pass.","suggestion":"Replace the inner loop at lines 91-98 with a single pass. Accumulate the running total into a dictionary keyed by sensor id, then emit the totals after the outer loop. This changes the order the totals are emitted in, so check whether any caller depends on the current ordering."}]
```

**3d. `### FORMATTING INSTRUCTIONS` (lines 291–302) — NEEDS A DECISION. See "Open question" below.**

**3e. This file has no `## OUTPUT LANGUAGE RULE` section.** Add the shared block as a new section immediately before `## CRITICAL FINAL REMINDER` (line 303), so the "critical final reminder" stays last.

---

### 4. `hindsight/core/prompts/callTreeAnalysisProcess.md` — code_analyzer, call-tree mode

Call-tree mode is opt-in (`use_call_tree` in `hindsight/orchestration/pipeline_code.py:341`). Included so the two modes don't diverge. Its existing content ordering — *what the callee does wrong → how the caller uses the result → why the caller is observably affected* — is preserved verbatim and only gains the budgets.

**4a. `## OUTPUT SCHEMA (per issue)` (lines 245–263):**

```diff
-  "issue": "string — one-sentence summary",
-  "description": "string — concrete explanation: what the callee does wrong, how the caller uses the result, why the caller is observably affected. Cite specific lines and variables.",
-  "suggestion": "string — actionable fix at the defect site (preferred) or at the call site"
+  "issue": "string — one sentence an engineer who has never opened either file can follow: what the callee does wrong, and how the caller is affected. Plain English, no jargon, no filler.",
+  "description": "string — 3-5 SHORT sentences in this order: what the callee is for and when it runs; what it does wrong; how the caller uses the result; why the caller is observably affected. One idea per sentence. Cite the specific lines and variables in both functions — several sites across files is expected here.",
+  "suggestion": "string — the concrete fix at the defect site (preferred) or at the call site, naming the file and function. Say what the fix costs or what could break. 2-4 short sentences."
```

**4b. `## ⚠️ OUTPUT SCHEMA PREVIEW` (lines 11–34)** — the preview uses `"..."` placeholders for these three keys. Leave as is; it is a shape preview and adding guidance there would duplicate 4a with no benefit.

**4c. `## OUTPUT LANGUAGE RULE` (lines 278–282) — replace with the shared block, keeping this file's extra parenthetical** as a fifth line: *"(The `propagation` array carries the chain in structured form; that is where it belongs.)"*

---

### 5. `hindsight/core/prompts/diffCallTreeAnalysisProcess.md` — git_simple_diff_analyzer, call-tree mode

**5a. `## OUTPUT SCHEMA (per issue)` (lines 210–228):**

```diff
-  "issue": "string — one-sentence summary",
-  "description": "string — what the change broke, how the caller is affected, with specific lines",
-  "suggestion": "string — actionable fix"
+  "issue": "string — one sentence an engineer who has never opened either file can follow: what the change broke, and how the caller is affected. Plain English, no jargon, no filler.",
+  "description": "string — 3-5 SHORT sentences in this order: what the changed code is for and when it runs; what the change broke; how the caller is affected; when that shows up. One idea per sentence. Cite the specific lines in both functions — several sites across files is expected here.",
+  "suggestion": "string — the concrete fix, naming the file and function. Say what the fix costs or what could break. 2-4 short sentences."
```

**5b. `## OUTPUT LANGUAGE RULE` (lines 243–247) — replace with the shared block, keeping the `propagation` parenthetical.**

---

### 6. `hindsight/core/prompts/outputSchema.json` — shared, code_analyzer's last word

The highest-priority single edit: this is the copy that arrives last in `code_analyzer`'s stage-4b request and currently overrides everything above it.

```diff
-        "issue": "Brief description of the issue",
-        "description": "Detailed explanation of the problem",
-        "suggestion": "How to fix this issue",
+        "issue": "One sentence a reader who has never opened this file can follow: what the code does and what is wrong with it",
+        "description": "3-5 short sentences: what the code is for and when it runs; the defect; what triggers it; the impact. One idea per sentence",
+        "suggestion": "The concrete change to make, naming file and function, and what it costs. 2-4 short sentences",
```

Kept terse — this is a shape template, not the place for the full rule. The full rule lives in the process prompts.

---

### 7. `hindsight/core/prompts/outputRequirements.md` — shared

```diff
-- Keep descriptions concise but informative
-- Solutions should be actionable and specific
+- `issue` is one sentence. `description` is 3-5 short sentences. `suggestion` is 2-4 short sentences.
+- One idea per sentence. A reader who has never opened the file must be able to follow it.
+- Explain any term of art the first time you use it, in three or four words.
+- Solutions should be actionable and specific, and should say what the fix costs or what could break.
```

---

## Explicitly NOT changing

### `hindsight/llm/stages.py` — the three JSON-repair fallbacks

`_fallback_code_issues` (line 160), `_fallback_diff_issues` (line 306), `_fallback_trace_issues` (line 375) are sent when a reply fails to parse as a JSON array. Their job is a **formatting** fix.

defragAI's equivalent repair prompt says, in as many words: *"Do not re-investigate and do not explain what went wrong — just emit the corrected JSON"* (`block_analyzer.py:1147-1149`). Adding prose guidance to a repair prompt invites the model to rewrite content when it was asked only to fix syntax, which risks losing findings that were already correct. They stay format-only.

### No new field on `CodeAnalysisIssue`

`hindsight/core/schema/code_analysis_result_schema.py` is untouched. defragAI's reference-free `context` field is folded into `issue` and reprised as the first clause of `description`.

### No humanization pass

defragAI's Layer 2 — the batched rewrite on a cheap model, with byte-protected code references and a fidelity check (`defragai/llm_reasoning/presentation/`) — is not part of this plan. It remains a possible follow-up. Everything here is prompt-only and costs nothing extra per run.

---

## Resolved — the `<br>` question

**Decision: option A, delete the instructions.** `traceAnalysisProcess.md:291-302` told the model to embed `<br>`-separated numbered lists inside `issue`, `description` and `suggestion`, which contradicts "3-5 short sentences, one idea per sentence".

Confirmed safe before removing: `grep -rn "<br>" --include="*.py" hindsight` returns **nothing**. No renderer produces, consumes, or depends on `<br>` in issue text, so the tag was being emitted into report fields that never interpreted it.

What was kept from that section: the requirement that `suggestion` name specific files and line numbers, with its two worked phrasings. It now lives under a `### SUGGESTION FORMAT` heading and gains one line — *"Write it as plain sentences. Do not embed HTML, markdown, or numbered lists inside the field."*

**Known remaining instance, out of scope:** `spindumpAnalysisProcess.md:320-321` carries the identical `<br>` instruction. `spindump_analyzer` was not in scope for this change, so it was left alone. It is the same latent defect and should get the same treatment when that analyzer is next touched.

---

## Progress log

**2026-09-03 — all 7 files applied.**

| File | Changes |
|---|---|
| `outputSchema.json` | 3 field values rewritten |
| `outputRequirements.md` | length/readability rules replace "keep descriptions concise but informative" |
| `analysisProcess.md` | schema ×3, response rules, worked example, `OUTPUT LANGUAGE RULE` |
| `diffAnalysisProcess.md` | schema ×3, response rules, worked example, `OUTPUT LANGUAGE RULE` |
| `traceAnalysisProcess.md` | schema ×3, required fields ×3, worked example, `<br>` deleted, `OUTPUT LANGUAGE RULE` added (new section) |
| `callTreeAnalysisProcess.md` | schema ×3, `OUTPUT LANGUAGE RULE` |
| `diffCallTreeAnalysisProcess.md` | schema ×3, `OUTPUT LANGUAGE RULE` |

`hindsight/llm/stages.py` untouched, as planned.

**Verification results:**

- `outputSchema.json` still parses; all 10 keys intact.
- `{output_schema}` placeholder intact in `outputRequirements.md`; no other `{...}` tokens introduced.
- All 3 rewritten inline worked examples parse as JSON.
- `pytest hindsight/tests/core/prompts/` → **95 passed**.
- `pytest hindsight/tests` → **1301 passed, 10 skipped, 61 errors**.

**The 61 errors are pre-existing and unrelated to this change.** Root cause: `hindsight/orchestration/session.py:155` constructs `AsyncRateLimiter` inside `AnalysisSession.create()`, which test fixtures call *outside* a running loop. `RateLimiter.__init__` (`hindsight/llm/rate_limit.py:36`) creates an `asyncio.Lock()`, and on Python 3.9 that binds to `get_event_loop()` at construction. The test then calls `asyncio.run(...)`, which makes a *new* loop, producing `RuntimeError: got Future <Future pending> attached to a different loop` from `worker.py:97`.

Evidence it is not caused by this change:
- `test_pipeline_code.py` fails the same 2 tests run alone as it does after an unrelated module — the failures are not ordering-induced by anything here.
- The error is an asyncio loop-binding `RuntimeError`; prompt text cannot produce one.
- Prompt-asset tests, which are the only tests that read these files, are fully green.

Fixing it means constructing the lock lazily on first `acquire()`. Out of scope — tracked here so it is not rediscovered.

---

## Verification

Prompt-only changes cannot be unit-tested for output quality. What can be checked:

1. **Prompt-asset tests still pass.** `hindsight/tests/core/prompts/test_prompt_builder.py` reads `outputSchema.json` (line 76) and asserts on `build_output_requirements()` (line 495). Confirm the schema still parses as JSON and the placeholder substitution still works:
   `/usr/local/bin/python3 -m pytest hindsight/tests/core/prompts/ -q`
2. **`outputSchema.json` remains valid JSON** — it is `json.loads`-ed into the prompt.
3. **No placeholder breakage.** `outputRequirements.md` contains the literal `{output_schema}` token, substituted in `prompt_builder.py:812`. Do not introduce other `{...}` tokens into that file.
4. **One real run per analyzer**, eyeballing the generated `issue` / `description` / `suggestion`:
   - `code_analyzer` — does `description` open with what the code is for?
   - `git_simple_diff_analyzer` — is the `+` line still named?
   - `trace_analyzer` — did the callstack narration ("A calls B which calls C") disappear?
5. **Full suite** — `/usr/local/bin/python3 -m pytest hindsight/tests -q`. No behavioural change is expected; this catches a prompt asset that failed to load.

---

## Order of work

1. Resolve the `<br>` open question.
2. `outputSchema.json` + `outputRequirements.md` — smallest, and fixes the contradiction that undercuts everything else.
3. `analysisProcess.md` — the reference implementation of the new wording.
4. `diffAnalysisProcess.md`, `traceAnalysisProcess.md` — the other two primary analyzers.
5. `callTreeAnalysisProcess.md`, `diffCallTreeAnalysisProcess.md` — opt-in modes, kept in step so they don't drift.
6. Run the verification above.

Steps 2–5 are independent of each other and can land separately. Step 3 before 4 is worth keeping: `analysisProcess.md` and `diffAnalysisProcess.md` share most of their wording, so settling it once avoids doing it twice.
