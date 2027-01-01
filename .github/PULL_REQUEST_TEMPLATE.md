## Summary

<!-- Briefly describe what problem this PR solves and what changed. -->

Closes #

## Changes

- 

## Verification

Paste the commands you ran locally and their results:

- [ ] `python -m pip check`
- [ ] `python -m compileall -q app tests`
- [ ] `python -m pytest -q --tb=short` (or targeted suites + explanation)
- [ ] Frontend checks (`npm run lint`, `npm test`, `npm run build`) if `web/` was modified

## Coverage & Safety Checklist

- [ ] No secrets, `.env`, local databases (`.secondpass/`), or generated benchmark files included.
- [ ] Failed/incomplete scans or missing prerequisites are reported honestly (never silently treated as clean).
- [ ] New behavior includes regression tests (both positive and negative/control cases where applicable).

## AI Assistance

<!-- Briefly note if you used AI tools to draft code or tests, and confirm you ran and verified every change locally. -->
