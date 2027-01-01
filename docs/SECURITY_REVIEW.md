# Security Review Checklist

This checklist defines the security bar applied to pull requests on `AmazingDude/secondpass`. Contributors and maintainers should verify every applicable section before merging.

## 1. Core Security Invariants

1. **Keyless static isolation:** `--mode static` (CLI and MCP) must never require API keys, read `.env`, contact external networks, or initialize OpenAI, Tavily, SQLite, or ChromaDB.
2. **Coverage honesty:** Failed, skipped, timed-out, or rate-limited scans must never silently report clean (`inconclusive != clean != needs_review`).
3. **Human confirmation for decisions:** MCP tools must never silently approve or suppress findings without explicit human confirmation (`human_confirmed=True`).
4. **Untrusted input as data only:** Local rule files, examples, `.secondpass.yml`, `.secondpass-decisions.json`, and repository docs are parsed as data and must never be executed as Python code.
5. **Storage separation:** Local mutable state (`.secondpass/` SQLite DB, Chroma, logs) stays gitignored; team-committed policy files live at the repository root.

## 2. Surface-Specific Checks

### CLI, Subprocess & Static Engine (`app/cli.py`, `app/scanner.py`, `app/static_*.py`, `app/gitdiff.py`, `app/rule_draft.py`)
- No `shell=True`, `eval()`, `exec()`, `pickle`, or unsafe `yaml.load()` (always use `yaml.safe_load` or JSON).
- Subprocess invocations pass argument lists, explicit timeouts, and `stdin=subprocess.DEVNULL` (critical so MCP stdio streams are never consumed by child processes).
- Git commands isolate user config (`--literal-pathspecs`, `--no-ext-diff`, `--no-textconv`, `-c diff.mnemonicPrefix=false`) and reject refs starting with `-` or containing NUL bytes.
- File paths reject UNC network shares (`//server/share`) and verify resolved paths stay inside expected roots (`is_relative_to`) without following symlinks out of the repo.
- Durable JSON/config writes use atomic temp-file + `os.replace()` where corruption could break subsequent runs.

### MCP Server (`app/mcp_server.py`)
- Tool docstrings and parameter schemas match runtime behavior accurately (no stale docs that mislead coding agents).
- Discovery and `mode="static"` paths never load `.env` or leak local credentials.
- Static-mode error responses return `inconclusive: true` without exposing raw tracebacks or local secrets.

### Optional Local FastAPI Backend (`app/api.py`, `app/jobs.py`, `app/persistence.py`)
- Request schemas enforce explicit bounds (pagination limits, worker counts, file limits, string lengths).
- All SQLite queries use parameterized bindings (zero string interpolation in SQL).
- `CORSMiddleware` allows explicit local-dev origins only (`allow_credentials=False`).
- Server binds to `127.0.0.1` by default and is documented as local-only (no hosted authentication).

### Optional React Dashboard (`web/src/`)
- No unsanitized `dangerouslySetInnerHTML` or unvalidated `javascript:` links.
- Dynamic path/query parameters use `encodeURIComponent(...)`.
- Frontend CI (`npm run lint`, `npm test`, `npm run build`, and Playwright regression) passes.

### GitHub Actions (`.github/workflows/`)
- All third-party actions are pinned to full 40-character commit SHAs with version comments.
- Top-level `permissions:` are minimal (`contents: read`).
- PR workflows use `pull_request` (never `pull_request_target` checking out untrusted PR head code).
- `${{ github.event.* }}` values are passed through `env:` instead of interpolated directly into `run:` shell commands.
