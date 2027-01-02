# secondpass

[![PyPI](https://img.shields.io/pypi/v/secondpass.svg)](https://pypi.org/project/secondpass/)
[![CI](https://github.com/AmazingDude/secondpass/actions/workflows/ci.yml/badge.svg)](https://github.com/AmazingDude/secondpass/actions/workflows/ci.yml)
[![Windows Package](https://github.com/AmazingDude/secondpass/actions/workflows/windows-package.yml/badge.svg)](https://github.com/AmazingDude/secondpass/actions/workflows/windows-package.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/AmazingDude/secondpass?style=social)](https://github.com/AmazingDude/secondpass/stargazers)

**Executable code-review memory and policy guardrails for AI coding agents and PRs.**

Stop repeating the same review comments to Claude Code, Cursor, Codex, and pull requests. `secondpass` turns recurring review feedback into deterministic, tested local Semgrep rules and fingerprinted human decisions that run without an extra LLM key across your CLI, MCP server (`secondpass-mcp`), and CI.

Optional BYOK LLM passes (Security + Architecture), durable SQLite history, a local React dashboard, and optional ChromaDB lesson memory are included when you want deeper review beyond static rules.

---

## Why secondpass?

- **Zero extra API key by default:** Your coding agent already has a frontier model. `secondpass-mcp` runs deterministic local checks and returns exact file/line evidence and honest coverage so your host agent can explain and fix issues directly.
- **Turn PR comments into executable rules:** `secondpass rule-draft` converts supported recurring review comments into local Semgrep rules and verifies them against your `--violation` and `--allowed` examples before saving.
- **Decision memory that sticks across runs:** Record `confirmed`, `false_positive`, `accepted_risk`, or `temporary_exception` (with expiry dates and revocation) in repo-committed `.secondpass-decisions.json` using line-independent finding fingerprints. Expired exceptions resurface automatically instead of silently grandfathering stale exemptions.
- **Honest coverage reporting:** Failed scanners, skipped files, untracked files, or rate-limited LLM calls are marked `inconclusive` or `not_applicable`, never silently reported as clean.

---

## Quickstart (No API Keys Needed)

Requires Python 3.10+ and Git (for `--diff`).

```bash
pip install secondpass
# Or install isolated with uv / pipx:
# uv tool install secondpass
# pipx install secondpass
```

Verify your local setup (reads no `.env` and makes no network calls):

```bash
secondpass doctor
```

<details>
<summary>Install from source (for contributors)</summary>

```bash
git clone https://github.com/AmazingDude/secondpass.git
cd secondpass
python -m venv .venv
# Linux / macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev,memory]"
```

</details>

### 1. Turn a recurring PR comment into a verified local rule

Preview a rule against violating and allowed examples before saving:

```bash
secondpass rule-draft "Always pass a timeout to client.fetch()" \
  --violation examples/rule-draft/violation.py \
  --allowed examples/rule-draft/allowed.py \
  --save .secondpass-rules.yml
```

Supported comment patterns today:
- `"Always pass a timeout to client.fetch()"` (required keyword argument)
- `"Do not call print()"` (disallowed call)
- `"Use logger.info() instead of print()"` (preferred replacement call)

Unsupported comments or qualifiers are rejected explicitly rather than guessed.

### 2. Check changed Python lines locally or in CI

Run keyless static checks against tracked Python changes (`HEAD` by default, or pass `--base origin/main`):

```bash
secondpass review --mode static --diff --rules .secondpass-rules.yml
```

For scripts and CI pipelines, add `--json` and `--fail-on-findings`:

```bash
secondpass review --mode static --diff --rules .secondpass-rules.yml --json --fail-on-findings
```

For Markdown reports, use `secondpass review --mode static --diff --format markdown`.

Static reviews support `--format text`, `--format json`, and `--format markdown` in single-file and diff modes. Text remains the default. `--json` is an alias for `--format json`. Conflicting output flags return exit code 2.

Exit codes with `--fail-on-findings`:
- `0`: scan completed and zero active findings matched
- `1`: scan completed and one or more active findings matched
- `2`: setup error or incomplete (`inconclusive`) coverage

Without `--fail-on-findings`, complete scans exit `0` (even with matches) and incomplete scans exit `1`.

You can also scan a single Python file without Git:

```bash
secondpass review path/to/file.py --mode static --rules .secondpass-rules.yml
```

Check explicit Python import boundaries across a project without an API key:

```json
{"forbidden": [{"source": "services", "target": "web", "rule_id": "no-services-web"}]}
```

Save this as `architecture.json` in the project root, then run:

```bash
secondpass architecture-check . --config architecture.json --json --fail-on-findings
```

The command emits JSON with static findings (file, line, exact import snippet,
rule ID) and coverage details. Module prefixes are relative to the scanned
directory. It exits `0` for complete coverage without violations, `1` for
violations, or `2` if parsing, reading, or resolving imports was incomplete.
Broken relative imports and dynamic imports require review; target Python code is
never executed.

This uses the Python standard library `ast` parser instead of integrating
`import-linter`: the latter provides richer graph contracts, but adds a
dependency and does not map directly to this tool's exact import snippets and
static `Finding` output. The focused checker handles explicit local edges and
reports imports it cannot prove as incomplete coverage.

### 3. Record and track human decisions (with expiry)

Suppress a verified false positive or record a time-bounded exception in `.secondpass-decisions.json`:

```bash
secondpass record-decision \
  --file app/ops.py \
  --rule-id local.require-timeout.client.fetch \
  --snippet 'client.fetch("healthcheck")' \
  --status temporary_exception \
  --expires 2027-06-01 \
  --reason "Internal healthcheck endpoint until client v2 lands"

secondpass list-decisions
```

Future `--mode static --diff` runs compute the same line-independent fingerprint (`sp-...`), keep active suppressions visible in `suppressed_count`, and automatically resurface expired exceptions for re-review.

---

## Use with Coding Agents (MCP)

`secondpass` ships an installed stdio MCP server (`secondpass-mcp`, or `python -m app.mcp_server`).

Smoke-test your local MCP installation without any API keys:

```bash
python -m app.mcp_client_smoke app/static_review.py --mode static
```

### Cursor / Claude Code / MCP Client Config

Point your client at the `secondpass-mcp` command inside your virtual environment:

```json
{
  "mcpServers": {
    "secondpass": {
      "command": "/absolute/path/to/.venv/bin/secondpass-mcp"
    }
  }
}
```

On Windows, use `C:\\path\\to\\.venv\\Scripts\\secondpass-mcp.exe`.

The `review_code` tool supports keyless static mode directly:
- Single file: `{"mode": "static", "path": "src/service.py", "rules_path": ".secondpass-rules.yml"}`
- Changed Python lines vs `HEAD`: `{"mode": "static", "diff": true, "rules_path": ".secondpass-rules.yml"}`

In static mode, `secondpass-mcp` does not read `.env`, contact external LLM providers, or touch SQLite/ChromaDB.

---

## Optional: Assisted LLM Reviews, SQLite History & Dashboard

When you want deeper security logic and cross-file architecture review beyond static rules, configure one LLM provider key in `.env` (copy from `.env.example`):

```env
LLM_PROVIDER=groq          # groq | openai | gemini | openrouter
GROQ_API_KEY=...
OPENAI_API_KEY=...
GEMINI_API_KEY=...
OPENROUTER_API_KEY=...
LLM_MODEL=                 # optional; leave empty for provider default
TAVILY_API_KEY=...         # optional web grounding
```

Optional semantic lesson memory (ChromaDB) is isolated behind the `memory` extra:

```bash
pip install -e ".[memory]"
```

Run assisted reviews via CLI (or pass `--no-memory` to skip ChromaDB):

```bash
secondpass review path/to/file_or_dir --no-memory
secondpass review --diff --no-memory
secondpass list-reviews
secondpass decide --review-id 1 --index 0 --accept --reason "Confirmed IDOR"
secondpass list-outcomes path/to/file.py
secondpass audit <job_id>
```

### Local FastAPI + React Dashboard (Optional)

```bash
# Terminal 1 (API on http://127.0.0.1:8000, OpenAPI at /docs)
python -m app.api

# Terminal 2 (UI on http://127.0.0.1:5173)
cd web && npm install && npm run dev
```

Keep the API local; it does not include hosted authentication. Writable state defaults to `.secondpass/` inside a Git checkout or per-user OS directories when installed as a wheel (override via absolute `SECONDPASS_DATA_DIR`).

---

## Architecture & Project Layout

```text
secondpass/
├── app/
│   ├── cli.py                # Typer CLI (review, rule-draft, record-decision, doctor, ...)
│   ├── mcp_server.py         # Stdio MCP server (secondpass-mcp)
│   ├── static_review.py      # Keyless single-file static engine
│   ├── static_diff.py        # Keyless git diff static engine
│   ├── rule_draft.py         # Comment -> verified local Semgrep rule drafter
│   ├── decisions.py          # Stable finding fingerprints & .secondpass-decisions.json
│   ├── scanner.py            # Semgrep subprocess wrapper & coverage checks
│   ├── supervisor.py         # Optional assisted Security + Architecture orchestration
│   ├── persistence.py        # Durable SQLite reviews, jobs, audit events & outcomes
│   ├── verified.py           # Human-verified outcomes + optional Chroma promotion
│   └── api.py / jobs.py      # Optional local FastAPI async job server
├── web/                      # Optional Vite + React dashboard
├── examples/rule-draft/      # Starter violation/allowed examples for rule-draft
├── benchmark/                # Detection-quality suites & REPORT.md
└── tests/                    # Offline unit, integration, and installed-wheel tests
```

Deeper docs:
- [ROADMAP.md](ROADMAP.md): Core wedge priorities and `v0.3.0` direction
- [ARCHITECTURE.md](ARCHITECTURE.md): Supervisor, Security/Architecture workers, and data flow
- [benchmark/REPORT.md](benchmark/REPORT.md): Scored benchmark methodology, provider comparisons, and honest limits
- [CONTRIBUTING.md](CONTRIBUTING.md): Local setup, CI verification commands, and contributor guidelines
- [SECURITY.md](SECURITY.md) & [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md): Private vulnerability reporting, safety boundaries, and PR security review checklist
- [CHANGELOG.md](CHANGELOG.md): Release history

---

## Contributing & SWoC

Contributions are welcome! Check [CONTRIBUTING.md](CONTRIBUTING.md) for local setup, test commands, and our [open issues](https://github.com/AmazingDude/secondpass/issues) labeled `SWoC27` and `good first issue`.

If `secondpass` saves you from repeating PR review comments, consider giving the repo a star so other developers can discover it.

## License

[MIT](LICENSE)
