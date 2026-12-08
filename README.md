# secondpass

A **personal security + architecture review agent**.

It runs Semgrep and an LLM logic/authorization pass, then an architecture pass, under one Supervisor. Findings share a schema and confidence gate. Security can retrieve curated personal lessons from Chroma; you record accept/reject decisions in SQLite. Optional Tavily web context. Built as a second pass over your own recurring mistakes, not a replacement for a full AppSec program.

Detection-quality journey, final numbers, and known limits: [`benchmark/REPORT.md`](benchmark/REPORT.md). System map: [`ARCHITECTURE.md`](ARCHITECTURE.md).

---

## What it does

| Surface | Role |
| --- | --- |
| **CLI** | Review a path or git diff; decide accept/reject; list reviews / outcomes / audit |
| **Supervisor** | Security → Architecture → combined summary |
| **Security** | Semgrep **and** LLM logic/authorization (additive) → schema → confidence gate |
| **Architecture** | Layering / dependency (and soft naming) with cross-file context + post-filters |
| **Memory** | Chroma: seed lessons **plus** human-confirmed accepted lessons (retrieval); SQLite: every accept/reject verified outcome (audit trail). Rejects stay SQLite-only. |
| **API** | FastAPI async jobs: submit → poll → results |
| **Dashboard** | Vite + React: Submit, Findings, History, Memory |
| **MCP** | Stdio `review_code` for Cursor / Claude Code / other clients |

**Coverage honesty:** if logic-review cannot complete (e.g. LLM rate limit), the review is **inconclusive**, not “clean,” and not the same as a low-confidence **needs review** finding. The CLI and dashboard treat those states separately.

---

## Architecture

```text
Triggers: CLI · API · MCP · Dashboard
                │
                ▼
          Supervisor
     ┌──────────┴──────────┐
     ▼                     ▼
 Security              Architecture
 Semgrep + logic       cross-file context
 schema → gate         schema → gate
     │                     │
     └──────────┬──────────┘
                ▼
   SQLite (reviews, audit, verified outcomes)
   + Chroma lessons (retrieval)
```

One Supervisor, two workers, same schema + gate. Chroma retrieves seed lessons and human-accepted promotions; SQLite stores every decision (rejects never enter Chroma). Hard post-filters after the LLM (category bleed, target attribution, insufficient structure, package/import-edge rules) are why Architecture precision moved. See the report.

---

## Requirements

- Python 3.10+
- Node.js 20+ (dashboard only)
- Git (for `--diff`)
- Semgrep (installed from the package's dependencies)
- API keys for assisted reviews: one of **groq** / **openai** / **gemini** / **openrouter**; **Tavily** optional

---

## Setup

Clone the repository and open its root directory.

```bash
git clone https://github.com/AmazingDude/secondpass.git
cd secondpass
```

### First review without keys

Install the base package and run a single-file static review through MCP.

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -m app.mcp_client_smoke app/static_review.py --mode static
```

If pip spends a long time resolving dependencies and you already have uv installed,
use `uv pip install --python .\.venv\Scripts\python.exe .` as the install step.
Run the same smoke command afterward.

**macOS and Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
python -m app.mcp_client_smoke app/static_review.py --mode static
```

Expect `"coverage_status": "ok"` and `"finding_count": 0` for this sample.
See [the static CLI example](#try-a-scan-without-model-keys) for a sample
project rule and [MCP](#mcp) for how to pass it to the smoke client.
On Windows, the package requires Semgrep 1.171.0 or newer to avoid older
distributions that can install without a native launcher.

Activate the environment before running the CLI and MCP examples below. On
PowerShell, run `.\.venv\Scripts\Activate.ps1`. The macOS and Linux
setup above already activates it.

### Assisted reviews

With the environment active, install the memory extra and copy the example
configuration for the default assisted workflow.

**Windows PowerShell**

```powershell
python -m pip install -e ".[memory]"
Copy-Item .env.example .env
```

**macOS and Linux**

```bash
python -m pip install -e ".[memory]"
cp .env.example .env
```

Lesson memory is optional. `pip install -e .` installs the base app without
ChromaDB; use it for static scans or assisted reviews with `--no-memory`.
The assisted default still requests memory: install `.[memory]` as shown above,
or disable retrieval explicitly. Requested memory that cannot run still makes
the review incomplete, and `search-memory` reports how to install ChromaDB.
Existing lesson data is not removed when installing without the extra.

For compatibility, `pip install -r requirements.txt` installs the app with
memory and the console script. Run it from the repository root; dependencies
are declared in `pyproject.toml`, not duplicated in the requirements file.

```env
LLM_PROVIDER=groq          # groq | openai | gemini | openrouter
GROQ_API_KEY=...
OPENAI_API_KEY=...
GEMINI_API_KEY=...
OPENROUTER_API_KEY=...
LLM_MODEL=                 # optional; leave empty for provider default
TAVILY_API_KEY=...
```

Only the key for your chosen `LLM_PROVIDER` is required. If `LLM_MODEL` is set to an OpenAI id while using Groq, Groq will 404: clear it or set a model that provider accepts.

Writable state depends on how SecondPass is run. A Git checkout keeps its existing
`.secondpass/secondpass.db`, `.chromadb/`, and `tool_calls.log`. An installed wheel
uses the operating system's per-user data and log directories instead of writing
beside its installed code. To choose an absolute writable directory for all three
stores, set `SECONDPASS_DATA_DIR` in the process environment before starting the
CLI, API, or MCP server. This does not migrate data between locations; existing
checkout history remains in place.

Run `secondpass --help` or `secondpass doctor` without credentials or network
access. Neither command loads `.env` or initializes lesson memory. `doctor`
lists local package versions, Semgrep launcher availability, and state paths.
It exits with status 1 for missing required packages, a missing Semgrep launcher,
or an invalid data-directory override. Use the keyless smoke command above to
check whether Semgrep starts and completes a scan.
Absent ChromaDB is labeled optional and does not fail this base inventory;
that does not mean an explicitly requested lesson-memory operation will work.

Primary Architecture eval numbers use **Groq** at temperature 0. OpenAI can disagree on neighboring Architecture labels for the same bug. See [`benchmark/REPORT.md`](benchmark/REPORT.md) §4.

---

## CLI

### Try a scan without model keys

After installing the Python package and its dependencies, run:

```bash
secondpass review path/to/file.py --mode static
```

This file-only mode uses a bundled first-party Semgrep rule for
`subprocess.run(..., shell=True)`. It does not load `.env`, call a model, retrieve
lessons or search the web; no provider key is needed. Matches are risky API
patterns to inspect, not confirmed vulnerabilities. Zero matches does not imply
the absence of security or architecture bugs. An incomplete scan exits with
status 1 and retains any available matches; a complete scan exits with status 0,
even when matches exist. Static scans are not saved to review history yet.

The bundled rule does not require registry downloads; metrics and version checks
are disabled. Semgrep must still run on your machine. The real-engine smoke test
runs on Linux CI. A local Windows check with Semgrep 1.171.0 also verified
matching, allowed, and invalid-rule cases through the installed MCP server. Directory reviews, the API and dashboard remain assisted workflows. MCP also supports
the file-only static mode described below. Omitting
`--mode` preserves the existing assisted default and its provider requirements.

To check a project-specific source pattern, select a local Semgrep YAML file:

```bash
secondpass review path/to/service.py --mode static --rules project-rules.yml
```

For example, save this as `project-rules.yml` to flag a direct
`import example.web` statement:

```yaml
rules:
  - id: project.no-web-import
    languages: [python]
    severity: WARNING
    message: Services must not import web handlers.
    pattern: import example.web
```

The selected file **replaces** the bundled rules for that scan. The output shows
the selected file, matching rule IDs and source locations. Paths are resolved
from the directory where you run the command. Missing files or directories are
rejected; invalid rules or incomplete scans exit nonzero, retaining available
matches. `--rules` requires `--mode static` and accepts a local file, not a registry
name or URL. Rules are not discovered automatically.

This example checks one import pattern in the selected Python file; it does not
check indirect dependencies or establish a repository-wide architecture contract.
The file-only scope, completed-scan exit status and history limitation above also
apply to custom rules. Assisted review and the API do not use these rules.

For scripts, add `--json` to a static scan.

```bash
secondpass review path/to/service.py --mode static --rules project-rules.yml --json
```

The command writes one JSON report to stdout with the same findings, coverage,
and scope fields as the static MCP tool. Exit status 0 means the scan completed,
including when rules match. An incomplete scan exits with status 1 and retains
available matches. Invalid command arguments can fail before a report is produced.

### Review a Python change without model keys

From a Git checkout:

```bash
secondpass review --mode static --diff --rules path/to/your-rules.yml
```

The command looks at the **current working tree against HEAD**, including files
added to the index. It is not a staged-only or GitHub pull request review.
It scans whole selected Python files and reports only matches that **start on
added or replaced lines**, with file, line, rule and evidence. Use a local
Semgrep rules file you trust; if omitted, only the narrow built-in rule runs.
Untracked files are counted but not read. Deleted files and changes without
new-side lines cannot produce a finding in this mode. The default limit is
ten files, adjustable with `--max-files`; each file is capped at 1 MiB.

Add `--json` for the coverage status, selected and skipped paths, rule matches
and base commit. Exit 0 means a completed check or nothing applicable, not
“safe to merge.” Incomplete coverage retains available findings and exits 1.
Non-Python changes, untracked files, and matches beginning outside new lines
are outside this check. No model, provider key, upload, or saved history.
This workflow is CLI-only; existing assisted diff and MCP modes are unchanged.

### Turn a review comment into a local rule

Paste a comment about a named Python call and provide one short example that
should match and one that should not. Try it on the included fixtures:

```bash
secondpass rule-draft 'Always pass a timeout to client.fetch()' --violation examples/rule-draft/violation.py --allowed examples/rule-draft/allowed.py
```

You should see a match at `violation.py:1` and no match in `allowed.py`.
Nothing is saved during preview. Add `--save project-review.yml` to the same
command to save the verified draft as a new file.

Use the same rule on your next change. From the Git repository root, edit a
tracked Python file and run:

```bash
secondpass review --mode static --diff --rules project-review.yml
```

For example, a new `client.fetch("weekly-report")` call should be listed by
file and line. Add `timeout=15` and rerun; that call no longer matches. The
check compares tracked Python lines with `HEAD`; it skips untracked files
and does not report existing matches on untouched lines. To check an entire
file instead, run `secondpass review path/to/service.py --mode static --rules project-review.yml`.

The command supports requiring an explicit keyword, banning a named call,
and recommending one call instead of another. For example, try
`Do not call print()` or `Use logger.info() instead of print()`. Replacement
rules flag the old call; they do not edit files. Scope qualifiers such as
“only in handlers” and general instructions such as “make retries reliable”
are not supported. The timeout example checks the presence of the keyword,
not whether its value is sensible or whether a `**kwargs` dictionary contains it.

For a useful allowed example, show the same call with the requested change.
Remove any inline Semgrep suppressions from the examples. Repeat
`--violation` or `--allowed` to cover more examples. A draft only
saves to a new file when every positive example matches, every allowed
example stays clear, and Semgrep completes the scan. This tests the rule
on your examples, not every possible use. Review the rule and try it on
a representative change before sharing it with your team. No GitHub
login, model key, or execution of example code is required.

### Assisted reviews and history

```bash
secondpass --help
# alternative without editable install: python -m app.cli --help

secondpass review path/to/file_or_dir
secondpass review --diff

# Directory reviews (bounded; same semantics as the dashboard)
secondpass review path/to/dir --max-files 10 --workers 2

secondpass decide --review-id <id> --index 0 --accept --reason "real IDOR"
secondpass list-reviews
secondpass list-outcomes
secondpass audit <job_id>

secondpass search-memory "user can read someone else's data"
secondpass search-web "OWASP broken access control A01"
```

Use either `review <path>` **or** `review --diff`, not both. For directories, `--workers` is concurrent **file** reviews; Security and Architecture still both run per file.

Lesson retrieval is enabled by default. Add `--no-memory` to file, directory or
diff reviews to skip lesson-store initialization and retrieval, including its
embedding startup/downloads. For example, run `secondpass review path/to/file.py --no-memory`.
This is not an offline mode: scanners, model review and optional
web research still use their existing configuration. Disabling retrieval is not
a coverage failure; requesting it when the store cannot initialize still makes
the review inconclusive. Explicit searches and human decision/promotion commands
are separate actions and are not disabled by this per-review option.

---

## API + dashboard

```bash
# Terminal 1
python -m app.api

# Terminal 2
cd web && npm install && npm run dev
```

API default: `http://127.0.0.1:8000`. Interactive OpenAPI docs: [`http://127.0.0.1:8000/docs`](http://127.0.0.1:8000/docs) (also `/redoc`). UI usually `http://127.0.0.1:5173` (`VITE_API_BASE` to override).

Views: **Submit**, **Findings**, **History**, **Memory**. After a job completes, Submit keeps the live timeline/audit trail; open Findings when ready. History shows **Incomplete** when coverage failed, not **Clean**. Directory submit supports `workers` / `max-files` / include-exclude (same as CLI).

Saved run lookup (local API): `GET /v1/runs` groups SQLite review records by
their recorded `job_id`; `GET /v1/runs/{job_id}` returns the group's worker
reviews with their original numeric review IDs. Both work without a live job
in memory. These are **legacy result projections**, not durable execution:
run lifecycle and overall coverage are unknown, even when a recorded worker
has `coverage_status=ok`. Missing request options, origin, snapshots and run
start/end times are not reconstructed. Worker findings, incomplete/unverified
signals and linked human decisions remain available through existing routes.

Both endpoints return `schema_version=1`, accept `limit` (1–100, default 50),
and return `snapshot_review_id` plus `next_before_review_id`. For the next page,
send the same snapshot as `snapshot_review_id` and the returned next ID as
`before_review_id`; stop when the next ID is null. Run groups are ordered by
their newest saved review ID, and detail records by review ID, both descending.
The snapshot freezes appended review records for that traversal, not source
content or execution state. Refresh without a snapshot to see newer records.
Records without a nonempty job ID remain individual reviews; audit-only jobs
have no result group. Exact lookup returns 404 when no linked reviews exist.
API requests and lifecycle transitions are saved before dispatch or publication.
`/reviews/jobs/{job_id}` retrieves these records after restart, including request
options, timestamps and any final report. A live executor retains a native OS
lock for each job. Lookup marks abandoned queued/running work **interrupted**,
never reruns it, and leaves saved worker findings available through History.
The dashboard stops polling interrupted jobs and displays a warning.

History now opens a paginated **Jobs** view, including requests with no saved
worker results. `GET /v1/jobs` returns metadata only, with execution status and
explicitly unknown overall analysis coverage. It accepts `limit` (1–100,
default 50), `snapshot_sequence` and `before_sequence`; pass the returned
`snapshot_sequence` and `next_before_sequence` to continue, stopping at null.
Jobs are ordered by recorded request insertion, newest first. The snapshot
fixes membership/order, not execution status. Refresh starts a new traversal.
Open a job to inspect its saved status and paginated worker results; this is
not live monitoring. Older individual worker reviews remain accessible in
the compatibility view (up to 200 rows). Legacy run endpoints are unchanged.

Job links use `#/history/jobs/<encoded_job_id>`; the job list is `#/history`
and older worker reviews are `#/history/workers`. Opening or reloading a job
link retrieves that recorded job, and browser back/forward restores the view.
Hash links work on static hosting without server rewrite rules. They are local
navigation links, not public share links or an authorization mechanism.
Individual saved worker reviews use `#/reviews/<review_id>`. Opening or reloading
one retrieves its original findings and coverage; Back to History returns to its
recorded job, or older worker reviews when no job ID was recorded. Missing reviews
show an error with a History recovery link, not a clean analysis result.
Submission-wide Findings at `#/findings` remains transient: after reload, reopen
the saved workers from History. Live monitoring is unchanged.

Memory keeps an explicit selection at `#/memory/reviews/<review_id>` across
reload and browser navigation. Opening Memory from a saved review keeps that
review even if it is outside the recent list; missing records never select a
different review automatically. The picker updates the link when you choose.

Use a local SQLite database on a filesystem supporting native file locking;
unsupported locking fails submission rather than silently using marker files.
Do not delete the database's adjacent `.job-locks` directory while any executor
or reader is active. Lock files intentionally remain to preserve their identity.
This is not a distributed queue, automatic resume, or a guarantee of global
concurrency limits across API processes. Failed storage/dispatch returns HTTP503
without acknowledging a runnable job. Completion means execution finished,
not that analysis was complete or found no issues. Legacy review groups are
not converted into completed jobs. No dashboard run browser or hosted
authentication is included; keep the API local.

---

## Docs map

| Doc | What it’s for |
| --- | --- |
| This README | Setup, CLI/API/MCP surfaces, benchmark snapshot |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | System map and wiring |
| [`Phase3_PRD.md`](Phase3_PRD.md) | Mentor-approved Phase 3 scope |
| [`benchmark/REPORT.md`](benchmark/REPORT.md) | Detection-quality journey and scored results |
| [`prompts.md`](prompts.md) | Chronological build / interaction log |
| [`REFLECTION.md`](REFLECTION.md) | What AI did well, where it failed, lessons learned |

---

## Benchmarks

```bash
python -m app.benchmark_run --label my_run
python -m app.benchmark_run_architecture --label my_arch_run
python -m app.benchmark_cross_worker --label my_cross_run
python -m app.benchmark_run_real_world --label my_real_world_run
```

Results JSON under `benchmark/results/` (gitignored). Written report: [`benchmark/REPORT.md`](benchmark/REPORT.md).

**Measured snapshot (accepted findings only; see REPORT for full A/B notes):**

| Suite | Provider | Precision | Recall | Notes |
| --- | --- | ---: | ---: | --- |
| Security own-suite | Groq | 1.0 | 1.0 | 4 planted classes + clean / reverse-bleed rows (2026-08-04; clean reconfirm 2026-08-09) |
| Security own-suite | OpenAI | 1.0 | 1.0 | Same planted suite (confidence-bucket run 2026-08-08) |
| Architecture own-suite | Groq | 1.0 | 1.0 | layering + dependency-direction fixtures |
| Architecture own-suite | OpenAI | 1.0 | 0.5 | Same fixtures; one evidence-bar / claim_unverified miss (provider gap) |
| Cross-worker | Groq | n/a | status **ok** | 0 findings both directions |
| Real-world Security mini-suite | OpenAI | 1.0 | 1.0 | **N=4** provenance CVE/teaching cases |
| Real-world Security mini-suite | Groq | 1.0 | 1.0 | Same **N=4** suite, independent A/B |

Semgrep-only on that real-world set scored **0/4** recall; logic-review carries those detections. Suites are intentionally narrow and single-file scoped. Provider-labeled rows only: do not mix OpenAI and Groq into one unlabeled score. Full confidence-bucket table and inconclusive-scoring notes: REPORT §5.

---

## MCP

```bash
secondpass-mcp
```

Configure your MCP client to launch `secondpass-mcp` over stdio. If the client
does not inherit the virtual environment's PATH, use the full path to
`.venv\Scripts\secondpass-mcp.exe` on Windows or `.venv/bin/secondpass-mcp`
on macOS and Linux. Existing setups can also use `python -m app.mcp_server`.

The server exposes `review_code`. Set the server's working directory to the
project you want to review. Default `mode="assisted"` accepts either a `path`
or `diff=true` and uses provider credentials from the server's environment.

For the same no-key, file-only scan as the CLI, call the tool with:

```json
{
  "path": "path/to/service.py",
  "mode": "static",
  "rules_path": "project-rules.yml"
}
```

Omit `rules_path` to use the bundled shell-invocation rule. Relative paths use
the server's working directory. Static calls do not load `.env`, call a model,
retrieve lessons or write review history; `memory_enabled` is ignored. The agent
hosting the MCP connection can interpret the returned evidence using its own
model access. That host may send tool results to its configured provider.

Static reports include raw `findings`, `finding_count`, `coverage_status`,
`inconclusive`, `analysis_scope="single_python_file_static_patterns"` and
`persisted=false`. Incomplete scans retain available matches. Invalid input
returns an inconclusive error, never a clean result. Completed zero-match scans
only mean the selected rules did not match; logic and repository-wide architecture
analysis were not performed. Static mode does not support directories or diffs;
`rules_path` is rejected in assisted mode.

To verify a keyless connection over stdio from the checkout, run:

```bash
python -m app.mcp_client_smoke app/static_review.py --mode static
python -m app.mcp_client_smoke path/to/file.py --mode static --rules project-rules.yml
```

Use paths relative to your current directory. The smoke client exits successfully
when the static scan completes, including when it finds matches. An incomplete
scan or MCP tool error exits with status 1. Omit `--mode` to smoke-test the
assisted workflow.

---

## Project layout

```text
secondpass/
├── app/                      # CLI, workers, API, memory, bundled security_lessons.json
├── web/                      # Vite + React dashboard
├── benchmark/
│   ├── fixtures/             # planted suite
│   ├── real_world/           # provenance CVE/teaching mini-suite
│   ├── ground_truth*.json
│   └── REPORT.md
├── tests/
├── requirements.txt
├── pyproject.toml            # local `pip install -e .` → `secondpass` CLI
├── .env.example
├── ARCHITECTURE.md
├── Phase3_PRD.md
├── REFLECTION.md             # Week 8: AI wins / fails / lessons
├── prompts.md                # chronological build log
└── README.md
```

---

## Notes & limits

- Personal tool, not a complete SAST platform. Do not claim reliability on arbitrary real-world repos from these numbers alone.
- Logic-review runs additively with Semgrep (not only when the static scan is empty). Inconclusive coverage ≠ clean ≠ needs_review.
- Verified outcomes are always written to SQLite. Human ACCEPT may also promote a concise lesson into Chroma for later retrieval; REJECT stays SQLite-only. Near-duplicates of existing lessons are skipped.
- Confidence is LLM self-reported; temperature=0 cuts variance, it does **not** calibrate confidence.
- Architecture label stability can be provider-dependent (`layering_violation` vs `dependency_direction` / claim_unverified).
- Local venv (or a local container) is enough to run the stack; public hosting is optional.
- `.env`, `.chromadb/`, `.secondpass/`, and `benchmark/results/*` stay local / gitignored.

---

## License

[MIT](LICENSE). Use, modify, and share freely.
