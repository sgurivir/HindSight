# Spindump analysis config

`processes` is the only spindump-specific key you normally need to set: it
selects which processes in the spindump get analyzed. Names are matched
case-insensitively against a process's **name**, **bundle identifier**, or the
**basename of its path**, so any of these work for the same process:

```json
"processes": ["abm-helper", "com.apple.abm.helper"]
```

A name that matches nothing is logged at WARNING with the closest available
names, so a typo surfaces immediately instead of silently analyzing zero
threads.

## The pre-filter keys

`skip_idle_threads`, `min_thread_samples`, and `require_repo_files` are cheap
non-LLM filters that run before any work item is built. All three are spelled
out in `example.json` **only to document their defaults** — omitting any of
them gives exactly the same behavior.

| Key | Default | Effect |
|---|---|---|
| `skip_idle_threads` | `true` | Drops threads where every root→leaf branch is parked in an event wait. Most threads in a system-wide spindump are. |
| `min_thread_samples` | `1` | Sample-count floor, independent of idle filtering. |
| `require_repo_files` | `true` | Skips threads that resolve no repository files *and* have no non-system symbols worth grepping — before any LLM call. |

Set `require_repo_files` to `false` when the repository builds into a binary
named differently from its source files, so threads with no index hit still
reach the LLM.

`--no-skip-idle-threads` on the command line overrides `skip_idle_threads`.

## What is deliberately absent

There is **no `astCallGraphDir` key**. This analyzer does not build an AST call
graph; the LLM navigates the repository with its read/grep tools plus the
shared knowledge store. What it relies on instead is the repository file index,
built automatically from `--repo`.
