# Secondpass Roadmap

**Core Wedge:** Turn recurring PR review comments into deterministic, tested local Semgrep rules (`rule-draft`) and fingerprinted human decisions (`.secondpass-decisions.json`) that run keyless across CLI, MCP (`secondpass-mcp`), and CI (`--fail-on-findings`).

Every feature is prioritized around one goal: making the first 5 minutes and repeat daily use in CLI, coding agents (Claude Code, Cursor, Codex), and GitHub Actions fast, accurate, and trustworthy without requiring extra LLM keys.

---

## Now (`v0.3.0` Target: Adoption & Core Loop)

- **Instant out-of-the-box value:** Expand the bundled keyless Python rule pack with high-signal, low-noise rules and control tests (`#66`).
- **Zero-flag repeat runs:** Project config via `.secondpass.yml` (`#56`).
- **Complete coding-agent decision loop:** Expose `list_decisions` and human-confirmed `record_decision` in `secondpass-mcp` (`#57`), plus apply `.secondpass-decisions.json` in single-file static mode (`#64`).
- **Trust & reliability fixes:** Dotfile path normalization (`#72`), graceful handling + atomic writes for `.secondpass-decisions.json` (`#73`), git `diff.mnemonicPrefix`/ext-diff isolation (`#74`), and MCP static-diff docstring/error-scope parity (`#75`).

## Next (Distribution, CI & Daily Ergonomics)

- **CI & PR integration:** Reusable GitHub Action (`#58`), `--format markdown` PR summaries (`#68`), and SARIF 2.1.0 for GitHub Code Scanning (`#55`).
- **Local developer workflow:** Pre-commit hook (`#60`), `--staged` keyless static diff (`#65`), `decisions check-expired` (`#69`), and bounded directory static scans (`#70`).
- **Copy-paste onboarding docs:** MCP client guides for Claude Code, Cursor, Codex, and VS Code (`#61`) and end-to-end rules + memory quickstart (`#71`).

## Exploring (Deep Differentiation)

- **Deterministic Python import-boundary checks** (`#59`): Enforce architectural layer rules deterministically alongside Semgrep rules.
- **Expanded `rule-draft` patterns** (`#67`): Disallowed keyword arguments and additional recurring PR comment patterns.
- **Optional dashboard & API polish** (`#62`, `#76`).

## Explicitly Out of Scope (For Now)

- Hosted multi-tenant SaaS or cloud repository ingestion.
- Autonomous agent suppression of findings without explicit human confirmation.
- Indiscriminate chat-history scraping or competing general-purpose agent frameworks.

---

Want to contribute? Browse open issues labeled `SWoC27` or `good first issue`, read [CONTRIBUTING.md](CONTRIBUTING.md), and comment `/assign` on an unclaimed issue.
