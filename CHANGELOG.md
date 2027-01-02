# Changelog

All notable changes to `secondpass` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `secondpass review --mode static --diff --staged` checks only staged Python
  changes against `HEAD` and ignores unstaged edits.

## [0.2.0] - 2027-01-01

### Added
- Keyless changed-line Python review (`secondpass review --mode static --diff`)
  with configurable `--base <ref>`, coverage tracking for deleted/skipped/untracked
  files, and JSON output.
- Explicit CI gate exit policy (`--fail-on-findings` for `--mode static`:
  exit `0` clean, `1` findings found, `2` incomplete/setup error).
- Keyless `diff=true` parity in `secondpass-mcp` (`review_code` with `mode="static"`).
- `secondpass rule-draft` CLI workflow to turn supported recurring PR review
  comments into tested local Semgrep rules with required `--violation` and
  `--allowed` examples before saving.
- Stable, line-independent finding fingerprints (`app/decisions.py`) and
  repo-scoped decision memory (`.secondpass-decisions.json`) with
  `record-decision` and `list-decisions` commands, supporting `confirmed`,
  `false_positive`, `accepted_risk`, `temporary_exception`, expiry dates, and
  revocation.
- Additive SQLite schema columns (`fingerprint`, `decision_status`, `expires_at`)
  on `verified_outcomes` plus `--status` and `--expires` flags on `secondpass decide`.
- Open-source community files (`SECURITY.md`, `CODE_OF_CONDUCT.md`,
  `CHANGELOG.md`, GitHub issue/PR templates, and `CODEOWNERS`).

### Changed
- Repositioned `README.md` around executable code-review memory and policy
  guardrails for AI coding agents and PRs, with keyless CLI/MCP workflows first
  and optional dashboard/BYOK surfaces clearly separated.
- Improved human-readable static CLI output with relative display paths and
  clearer complete/incomplete headers.

## [0.1.0] - 2026-12-07

### Added
- Keyless single-file static CLI and MCP review (`--mode static`, `--rules`,
  `--json`, `secondpass-mcp` launcher).
- Multi-worker Supervisor (Security + Architecture) with shared Pydantic schema,
  confidence gate, deterministic post-filters, and honest `inconclusive` coverage.
- Durable SQLite review history, job lifecycle recovery, audit trail, and
  optional ChromaDB lesson memory (`pip install -e ".[memory]"`).
- FastAPI async job API and Vite + React dashboard.
- Linux and Windows packaging CI suites.
