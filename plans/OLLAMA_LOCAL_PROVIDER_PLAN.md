# Ollama as a Local LLM Provider for Hindsight Analyzers

Status: design proposal (no code changed yet)
Target config surface:

```json
{
  "api_end_point": "http://localhost:11434/v1/chat/completions",
  "model": "muse-glimmer:30b-mlx",
  "llm_provider_type": "ollama",
  "credentials": ""
}
```

## Verdict

**Yes — one codebase, one transport, no second client.** Ollama's OpenAI-compatible
endpoint accepts the payload `hindsight/llm/bedrock.py:build_payload` already emits,
*verbatim*, and returns a body `hindsight/llm/client.py:_extract_text` already parses
correctly. The work is **not** a new provider implementation; it is a thin
**provider-shaping layer**: registering the provider name, bypassing Apple credential
resolution, and replacing four Bedrock/Claude-tuned numbers (context window, output cap,
timeout, retry/rate policy) with provider-aware values.

Do **not** introduce an `OllamaProvider` class, and do not adopt LiteLLM/an OpenAI SDK.
Both would duplicate the retry, auth-refresh, conversation-logging, and token-accounting
behavior that `AsyncLLMClient` centralizes, for zero protocol gain.

## Evidence (measured, not assumed)

Probed against the running local server on this machine — Ollama **0.32.7**, model
`muse-glimmer:30b-mlx` (32.3B params, nvfp4, 22.2 GB resident in VRAM, 64 GB machine),
`/api/show` reports `context_length = 131072`, capabilities `completion, vision, tools,
thinking`.

| Probe | Result | Consequence for the design |
|---|---|---|
| POST the exact current payload (`model`, `max_tokens`, `messages` with `cache_control` on the system message, `stream: false`) plus `Authorization: Bearer ` (empty) | **200 OK**, clean answer | Transport works unchanged; unknown fields are ignored; empty bearer accepted |
| Response shape | `choices[0].message = {role, content, reasoning}`, `usage = {prompt_tokens, completion_tokens, total_tokens}` | `_extract_text` (client.py:293-301) works as-is; `usage` mapping (client.py:156-157) already falls back to `prompt_tokens`/`completion_tokens` |
| 66,380 chars of C-like source in one prompt | `prompt_tokens = 26042`, **no truncation**, 140.3 s wall | Effective `num_ctx` is the full 131072 (confirmed via `/api/ps`); **prefill ≈ 190 tok/s** |
| Tokenizer density on that source | 66,380 / 26,042 = **2.55 chars/token** | The hardcoded `len(text) // 3` estimator (bedrock.py:195-197) **under-counts by ~18%** for this model |
| Decode rate | **≈ 31 output tok/s** | An 8k-token analysis answer costs ~4.5 minutes of decode |
| `max_tokens: 400`, thinking model left at default | `completion_tokens = 400`, **all spent on `reasoning`**, `content = ""`, `finish_reason = "length"` | Silent failure mode: `_extract_text` returns `""`, the stage extractor finds no JSON, and `iterate.py` burns its 20-iteration budget |
| Same request with `"reasoning_effort": "none"` | `reasoning` empty, `content = '{"ok": true}'`, 1.8 s | This is the fix. `"think": false` is **ignored** by `/v1/chat/completions` (only the native `/api/chat` honors it) |
| Model's baked sampling defaults (`/api/show`) | `temperature 1`, `top_k 64`, `top_p 0.95` | Too hot for the JSON-emission protocol; must send explicit `temperature`/`top_p` |

## Why the existing pipeline is protocol-compatible

Three prior design choices make this cheap:

1. **Tool calls are plaintext JSON, not provider-native tool-use.**
   `hindsight/llm/tool_protocol.py:1-20` — the model emits
   `{"tool": "readFile", ...}` in its response text and `extract_tool_requests()`
   regex-scans for it. No `tools[]` schema translation, no `tool_use`/`tool_result`
   block mapping. The same prompts and the same 20-iteration loop
   (`hindsight/llm/iterate.py`) work against any chat endpoint.
2. **Stage outputs are extracted from free text**, not from a structured-output API
   (`hindsight/llm/json_extract.py`, `stages.py`).
3. **One choke point for every LLM call.** All five construction sites
   (`orchestration/session.py:134`, `llm/sync_bridge.py:139`,
   `orchestration/pipeline_security.py:65`, `analyzers/directory_classifier.py:439`,
   `core/proj_util/file_or_directory_summary_generator.py:93`) build an
   `LLMClientConfig` and hand it to `AsyncLLMClient`. Shaping applied inside
   `build_payload`/`build_auth_state` reaches every analyzer — code, diff, trace,
   spindump, perf, data-flow, issue filters — at once.

## What actually blocks Ollama today

These are hard blockers, in the order a run hits them.

### B1 — Config validation rejects the provider outright
`hindsight/utils/config_util.py:34` → `SUPPORTED_LLM_PROVIDER_TYPES = ["aws_bedrock"]`.
`validate_config_values` (config_util.py:173-177) appends an error, and
`load_and_validate_config` raises `ConfigValidationError`. The run dies before any LLM
call. (`api_end_point` passing an `http://` URL is already allowed — config_util.py:135-138.)

### B2 — Empty `credentials` triggers AppleConnect, then skips analysis
`get_api_key_from_config` (config_util.py:424-441) → `get_api_key` (api_key_util.py:287-313):
with empty credentials it shells out to `/usr/local/bin/appleconnect` (30 s timeout). Then
either

- it succeeds → an Apple OAuth token is sent as the bearer to localhost (harmless but
  wrong, and it seeds `AppleConnectTokenManager` refresh in `bedrock.py:93-99`), or
- it fails → `api_key` is `None` → **`code_analyzer.py:543-546` returns `(0, 0)` and skips
  code analysis entirely**, with only a warning.

There are ~20 `if not api_key` guard sites (code_analyzer.py:521/543, analysis_runner.py:344/585,
base_analyzer.py:122, trace_analyzer.py:397, spindump_analyzer.py:225/528, perf_analyzer.py:351,
unified_issue_filter.py:396, project_summary_generator.py:1339-1346,
file_name_extractor_from_trace.py:48, …).

### B3 — Model limits are silently wrong, which corrupts the input budget
`ModelLimits._normalize_model` (core/constants.py:246-251) splits on `":"` for
non-`anthropic` model strings, so `muse-glimmer:30b-mlx` → `"30b-mlx"` — the model family
is thrown away. Nothing matches, so the defaults apply: `context_window = 200_000`,
`max_output_tokens = 8_192`.

`build_payload` (bedrock.py:176-184) then computes
`max_input_tokens = 200_000 - 64_000 = 136_000` and **permits a prompt larger than the
model's real 131,072-token window**. The server truncates silently; the model analyzes a
half-fed prompt and returns confident nonsense. Combined with the 18% estimator
under-count (2.55 vs 3.0 chars/token), the true overshoot can exceed 60%. This is the
single most dangerous item on the list — it produces *wrong analysis*, not an error.

### B4 — Call-tree prompt budget is 4.5× the model's window
`CALL_TREE_ANALYSIS_MAX_CHARS = 1_500_000` (core/constants.py:157, explicitly "Tuned for
Opus 4.7 (1M context window)"). At the measured 2.55 chars/token that is ~590k tokens
against a 131k window. Best case `build_payload` raises `ValueError` → `LLMFatalError`
(client.py:150-151) and every call-tree analysis fails; worst case it slips under the
inflated B3 budget and gets truncated.

### B5 — Thinking eats the answer
Measured above: with default `reasoning_effort`, the model can spend its whole output
budget on `reasoning` and return `content: ""`. `_extract_text` returns `""` rather than
raising, so the failure is invisible and expensive (up to 20 iterations of retry
guidance).

### B6 — Retry/timeout/concurrency policy is tuned for a cloud quota
- `DEFAULT_RETRY_DELAYS = (60, 60, 90)` (client.py:41) — a 60 s backoff on a local
  process is nonsense; the realistic local failures are `ECONNREFUSED` (server not
  running) and model-load stalls.
- `timeout = 300.0` (bedrock.py:47) — **too short**: 26k prompt tokens already took
  140 s, so a 60k-token prompt exceeds 300 s in prefill alone and the request is
  retried into a loop of identical timeouts.
- `AsyncRateLimiter(40 req / 240 s)` (constants.py:9-10) — irrelevant locally.
- `CODE_ANALYZER_DEFAULT_WORKERS = 3` (constants.py:42) — actively harmful: 3 concurrent
  requests to one Ollama model serialize in the server's queue and multiply KV-cache
  residency on a 64 GB box.

## Design

### Principle
Every change is gated on the provider and defaults to today's behavior. `aws_bedrock`
paths keep byte-identical payloads, headers, retries, and budgets. No new dependency.

### Carry the provider into the client

`LLMClientConfig` (bedrock.py:36-50) is the only object every call path already shares.
Add fields with defaults so all five construction sites compile unchanged:

```python
@dataclass(frozen=True)
class LLMClientConfig:
    api_url: str
    model: str
    max_tokens: int = 64000
    timeout: float = 300.0
    api_key: str = ""
    credentials: str = ""
    project_credentials: str = ""
    # new
    provider: str = DEFAULT_LLM_PROVIDER_TYPE   # "aws_bedrock" | "ollama"
    context_window: int = 0                     # 0 → resolve via ModelLimits / probe
    max_output_tokens: int = 0                  # 0 → resolve
    extra_body: Mapping[str, Any] = field(default_factory=dict)  # merged into payload
```

`AnalysisContext` (orchestration/context.py:69-73) gains `llm_provider_type`,
`context_window`, `max_output_tokens`, read from config in `from_config`; `session.py:133-140`
passes them through. `sync_bridge.make_client_config_from_dict` and
`pipeline_security.open_security_llm` do the same from their dict configs.

Rejected alternative: a module-level global or env var for the provider. It breaks the
one-session-per-repo model and makes mixed-provider runs (local code analysis + Bedrock
issue filtering) impossible.

### Provider profiles

One table, consulted by `build_payload`, `build_auth_state`, and `AsyncLLMClient.__init__`:

| Knob | `aws_bedrock` (unchanged) | `ollama` |
|---|---|---|
| Auth header | current Apple/FloodGate/OIDC dispatch | omit `Authorization` entirely; never call AppleConnect |
| SSL verify | current logic | n/a (`http://`), keep `verify=True` for `https://` remotes |
| `cache_control` on system msg | yes | no (ignored server-side; omit to keep logs honest) |
| Extra payload fields | none | `reasoning_effort: "none"`, `temperature: 0`, `top_p: 1`, `seed` if configured |
| Chars per token | 3 | 2.5 |
| Context window | `ModelLimits` | config `context_window` → `/api/show` probe → 8192 |
| Output cap | `ModelLimits` | config `max_output_tokens` → 8192 |
| Timeout | 300 s | 1800 s |
| Retry delays | (60, 60, 90) | (2, 5, 10) |
| Rate limit | 40 / 240 s | effectively off (e.g. 10_000 / 60 s) |
| Workers | 3 | 1 |
| `max_iterations` | 20 | 8 |
| Call-tree char budget | 1_500_000 | 200_000 |

`reasoning_effort` should be configurable (`"thinking": true` in config → drop the field
and raise `max_output_tokens`), because reasoning genuinely helps analysis quality — it
just must not be allowed to consume the entire output budget silently.

### Context-window resolution for Ollama

Do **not** route Ollama model IDs through `ModelLimits` (B3). Resolve in this order:

1. explicit `context_window` / `max_output_tokens` in the config;
2. a one-time `GET /api/show` at session creation, reading `<architecture>.context_length`
   (`131072` for `muse-glimmer:30b-mlx`) — cached on the session, never per request;
3. conservative fallback `8192` with a loud warning.

Same preflight also validates that the model is actually pulled (`GET /api/tags`) and
turns "model not found" into an actionable message (`ollama pull <model>`) instead of a
404 mid-run. Note that a 131k KV cache on top of 22 GB of weights is a real memory risk
on a 64 GB machine — cap the *effective* window at `min(probed, configured_cap)` and
default the cap to something like 65_536.

Separately, fix `_normalize_model` so the `":"` split only strips a known provider prefix
(`aws:`), rather than discarding everything before the first colon — the current behavior
maps any tagged model name to `DEFAULT_CONTEXT_WINDOW`.

### Credentials

Make `get_api_key_from_config` provider-aware and stop it from ever invoking AppleConnect
for local providers. Two options:

- **Recommended: sentinel.** Return the non-empty string `"local-ollama"` for
  `llm_provider_type == "ollama"`. All ~20 `if not api_key` guards keep working untouched,
  and the codebase already has this pattern (`"dummy-key"` in
  `issue_filter/llm_filter.py:52`, `response_challenger.py:73`,
  `trace_response_challenger.py:61`). `build_auth_state` drops the header for `ollama`, so
  the sentinel never leaves the process.
- Alternative: add `provider_requires_credentials()` and rewrite every guard to
  `if requires and not api_key`. Cleaner semantics, ~20 edit sites across 12 files, higher
  regression surface for the Bedrock path. Worth doing later as a cleanup, not as part of
  this change.

### Response handling

In `_extract_text` (client.py:283-309): when `content` is empty/whitespace, check
`message.reasoning` (and `finish_reason == "length"`). Raise `LLMResponseShapeError` with
a message naming the cause ("output budget exhausted by reasoning tokens") instead of
returning `""`. This converts B5 from a silent 20-iteration burn into one clear failure,
and it is a strict improvement for Bedrock too.

In `_post_with_retries`: treat `httpx.ConnectError` to a loopback host as fatal, not
transient — "no LLM server at http://localhost:11434 — is `ollama serve` running?" beats
three retries spaced 2/5/10 s apart.

## Expected performance, stated plainly

At 190 tok/s prefill and 31 tok/s decode, with **no prompt caching available** (Ollama
ignores `cache_control`, so every iteration of `iterate.py` re-prefills the entire grown
conversation):

- One 40k-token call-tree prompt: ~3.5 min prefill + ~2-4 min decode per iteration.
- A 4-iteration tool loop on that prompt: **20-40 minutes for a single function/tree**,
  because iterations 2-4 re-prefill an ever-larger conversation.
- Bedrock with 1h system-prompt caching does the same work in well under a minute.

So: local Ollama is a viable path for **development, prompt iteration, offline/air-gapped
work, and small targeted runs** (`--num-functions-to-analyze 1..5`, call-tree depth 2-3).
It is not a drop-in replacement for whole-repo Bedrock runs, and the plan should not
pretend otherwise. Two mitigations worth building in the same change: lower
`max_iterations` for Ollama (8), and prefer the smaller per-function stages (4a/4b) over
whole-call-tree-at-once prompts when the provider is local.

Quality is the other open risk. A 32B model must satisfy the same JSON-shape contracts
(`stages.py` extractors + validators) and the same tool protocol as Opus. The mitigations
already exist — extractor fallback guidance, `_fallback_*` re-prompts, validators — but
expect a materially higher soft-failure rate. Measure it (see below) rather than assume.

## Implementation phases

**Phase 1 — make the config legal and credential-free** (blockers B1, B2)
1. `config_util.py:34` — add `"ollama"` to `SUPPORTED_LLM_PROVIDER_TYPES`.
   (Existing tests only assert membership, e.g. `tests/utils/test_config_util.py:48,65` —
   no exact-list assertion to break.)
2. `config_util.get_api_key_from_config` — provider-aware; return the local sentinel for
   `ollama`, never call AppleConnect.
3. `config/llm_providers/llm_providers_data/ollama.json` +
   `example_configs/repo_analysis/ollama_local.json`.
4. `LLMProviderConfig.__init__` (llm_provider_config.py:64-101) — its env-var loading is
   already fenced behind `if provider_type == 'aws_bedrock'`; add an `ollama` branch only
   for an optional `OLLAMA_HOST` override.
5. Config schema additions: `context_window`, `max_output_tokens`, `thinking`,
   `temperature` (all optional) in `CONFIG_SCHEMA` — otherwise they log
   "Unexpected configuration key" warnings (config_util.py:114-117).

**Phase 2 — provider-aware payload and limits** (B3, B4, B5)
6. `LLMClientConfig` + `AnalysisContext` + the five construction sites carry `provider`
   and the resolved limits.
7. `build_auth_state` — `ollama` branch: no `Authorization`, no token manager.
8. `build_payload` — profile-driven: skip `cache_control`, merge `extra_body`, use the
   profile's chars-per-token and resolved window in the budget check.
9. `ModelLimits._normalize_model` colon fix; Ollama limits resolved by config/probe.
10. Ollama preflight (`/api/tags` + `/api/show`) at session creation.
11. `_extract_text` empty-content-with-reasoning error.

**Phase 3 — operational defaults** (B6)
12. Per-provider `timeout`, retry delays, fatal `ConnectError` on loopback.
13. Per-provider rate limit, `max_workers`, `max_iterations`, call-tree char budget —
14. all read through the profile so a config can still override any of them.

**Phase 4 — docs and tests**
15. `docs/OLLAMA_LOCAL_PROVIDER.md`: setup, `OLLAMA_CONTEXT_LENGTH`/`OLLAMA_NUM_PARALLEL`
    notes, memory guidance, expected runtimes, recommended scoped-run flags.
16. Tests: provider registry; `build_payload` shape per provider (asserting the Bedrock
    payload is byte-identical to today); sentinel credential path; `_extract_text`
    reasoning case; limits resolution incl. the `muse-glimmer:30b-mlx` normalization; a
    `@pytest.mark.integration` live smoke test skipped when `localhost:11434` is absent.

Phases 1-3 are the minimum for a working run. Estimate: ~2 days for 1-3, ~1 more for 4.

## Acceptance criteria

1. The user's four-key config runs end-to-end against a local server with `credentials: ""`,
   with **no** `appleconnect` invocation (assert via subprocess spy) and no
   `Authorization` header on the wire.
2. `hindsight/example_configs/repo_analysis/*.json` Bedrock runs produce a payload and
   header set byte-identical to pre-change (golden-payload test).
3. A prompt exceeding the resolved Ollama window raises `LLMFatalError` before the POST —
   never a silently truncated server-side prompt.
4. With `reasoning_effort: "none"`, a 1-function code analysis yields a schema-valid
   stage-4b result.
5. `TokenTracker` reports `Provider Type: ollama` with non-zero input/output token counts
   (already flows from `usage`; token_tracker.py:159).
6. Killing `ollama serve` mid-run produces one actionable fatal error, not 3× retries.

## Out of scope

- Native `/api/chat` transport and `options.num_ctx` control. Only needed if a future
  Ollama version regresses the OpenAI-compat surface or if per-request `num_ctx` becomes
  necessary; `extra_body` covers the interim.
- Provider-native tool calling. The plaintext JSON protocol is the portability guarantee
  (tool_protocol.py:17-19) — keep it even though this model advertises `tools`.
- Local embeddings / dedupe changes.
- OpenAI, vLLM, LM Studio. All three speak the same endpoint, so the profile table
  generalizes; adding them is a table entry, not a design.
