## Summary

<!-- Briefly describe in your own words what problem this PR solves and what changed. -->

Closes #

## Changes

- 

## Verification

Paste the commands you ran locally and their results:

- [ ] `python -m pip check`
- [ ] `python -m compileall -q app tests`
- [ ] `python -m pytest -q --tb=short` (or targeted suites + explanation)
- [ ] Frontend checks (`npm run lint`, `npm test`, `npm run build`) if `web/` was modified

## Coverage, Security & Docs Checklist

- [ ] Linked to an approved/assigned issue (no unrelated refactors or drive-by churn).
- [ ] No secrets, `.env`, local databases (`.secondpass/`), or generated benchmark files included.
- [ ] Failed/incomplete scans or missing prerequisites are reported honestly (never silently treated as clean).
- [ ] New behavior includes regression tests (both positive and negative/control cases where applicable).
- [ ] `README.md` / `docs/` updated if CLI flags, exit codes, output schemas, or MCP tools changed.

## AI Assistance

<!-- If you used AI tools (Codex, Claude Code, Cursor, Copilot, etc.) to draft code or tests, state which tool you used, confirm you reviewed and understood every changed line yourself, and write this PR description in your own words. -->
