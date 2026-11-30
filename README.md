# Hindsight

LLM-powered static analysis tool for finding bugs and performance issues in Swift, Objective-C, and other codebases.

## Installation

Hindsight targets **Python 3.14.6** (pinned in `.python-version`).

```bash
brew install python@3.14
```

### 1. Create a virtual environment

```bash
python3.14 -m venv .venv
source .venv/bin/activate
```

### 2. Install Python dependencies

```bash
python3 -m pip install -r requirements.txt
```

## Usage

### Generate a config file for a repo

```bash
python3 -m dev.generate_repo_config --repo ~/src/my-project --output <path>
```

### Run code analysis

```bash
python3 -m hindsight.analyzers.code_analyzer \
  --config ./hindsight/example_configs/repo_analysis/some_repo.json \
  --repo ~/src/some_repo/
```

### Download hotspots

```bash
python3 dev/hotspots/download_hotspot.py \
  --daemon some_daemon \
  --dataset "Some_Seed_3_(23T5558e)" \
  --device N210 \
  --output-dir ~/bugs/hotspots/some_repo/
```

### Run trace analysis (hotspot processing)

```bash
python3 -m hindsight.analyzers.trace_analyzer \
  --config ./hindsight/example_configs/hotspot_analysis/example.json \
  --repo ~/src/some_repo \
  --hotspot ~/bugs/hotspots/some_repo/20260507_220026_some_daemon_hotspot_data.json
```

### Run spindump analysis

Reads a macOS/iOS spindump, selects the processes named in the config's
`processes` list, and analyzes each of their thread callstacks for speed
improvement opportunities.

```bash
python3 -m hindsight.analyzers.spindump_analyzer \
  --config ./hindsight/example_configs/spindump_analysis/example.json \
  --repo ~/src/some_repo \
  --spindump ~/bugs/spindumps/spindump.4.txt \
  --num-threads-to-analyze 5
```

Useful flags:

| Flag | Default | Effect |
|---|---|---|
| `--processes NAME [NAME ...]` | config's `processes` | Override which processes to analyze. Matches process name, bundle identifier, or path basename, case-insensitively. |
| `--num-threads-to-analyze` / `-n` | `50` | Cap the number of threads sent to the LLM. `0` analyzes all of them. |
| `--max-analysis-workers` | `2` | Threads analyzed concurrently. |
| `--no-skip-idle-threads` | off | Also analyze parked threads. Idle filtering is **on by default** — most threads in a system-wide spindump are waiting for their next event, and sending them is wasted spend. |
| `--generate-report-from-existing-issues` | off | Rebuild the HTML report from results already on disk, with no LLM calls. |

Output lands in `~/llm_artifacts/{repo}/` (override with `--out-dir`):
results under `results/spindump_analysis/`, the HTML report under
`results/html_reports/`.

Unlike trace analysis, this analyzer builds **no AST call graph** — the LLM
navigates the repository with its read/grep tools plus the shared knowledge
store, backed by a repository file index built from `--repo`. Finding nothing
on a given thread is an expected, non-error outcome.

### Run data flow analysis

Builds an AST call graph and call tree, then checks how data moves through the
code. By default it looks for **logic bugs** in data flows (nil mismatches, unit
and format disagreements, lost updates, asymmetric encode/decode). Security
vulnerability checks (source-to-sink flows against the CWE catalog) run only
when `--check-vulnerabilities` is passed.

```bash
# Check data flows for logic bugs (default; same as --check-data-flows)
python3 -m hindsight.analyzers.data_flow_analyzer \
  --config ./hindsight/example_configs/repo_analysis/some_repo.json \
  --repo ~/src/some_repo

# Check for security vulnerabilities only
python3 -m hindsight.analyzers.data_flow_analyzer \
  --config ./hindsight/example_configs/repo_analysis/some_repo.json \
  --repo ~/src/some_repo \
  --check-vulnerabilities

# Check both data flows and security vulnerabilities in one run
python3 -m hindsight.analyzers.data_flow_analyzer \
  --config ./hindsight/example_configs/repo_analysis/some_repo.json \
  --repo ~/src/some_repo \
  --check-data-flows --check-vulnerabilities

# Rebuild the data flow HTML report from results already on disk (no LLM calls)
python3 -m hindsight.analyzers.data_flow_analyzer \
  --config ./hindsight/example_configs/repo_analysis/some_repo.json \
  --repo ~/src/some_repo \
  --generate-report-from-existing-issues
```

Useful flags:

| Flag | Default | Effect |
|---|---|---|
| `--check-data-flows` | on unless `--check-vulnerabilities` is given | Check data flows for logic bugs. |
| `--check-vulnerabilities` | off | Check source-to-sink flows for security vulnerabilities. Without `--check-data-flows`, only this check runs. |
| `--num-data-flows-to-analyze N` | no limit | Cap the number of new data flows sent to the LLM in this run; cached results are still reported. |
| `--generate-report-from-existing-issues` | off | Rebuild the HTML report(s) for the selected checks from results already on disk, with no LLM calls. |

See `docs/DATA_FLOW_ANALYZER.md` for details.

### Run diff analysis

```bash
python3 -m hindsight.diff_analyzers.git_simple_diff_analyzer \
  --repo ~/src/some_repo \
  --config ./hindsight/example_configs/repo_analysis/some_repo.json \
  --c1 eae7b0b8878a46739a11e6113dbcf6da3efcc7e6 \
  --c2 8e87ed4b8f39d6fd9cd1b3bd2b609d9a4849ed26 \
  --out_dir /tmp/
```
