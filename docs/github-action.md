# GitHub Action: keyless PR diff checks

`secondpass` ships a composite GitHub Action (`action.yml` at the repository root) so any Python repository can run the keyless static diff review on pull requests. It needs no LLM API keys and no secrets.

The action runs:

```bash
secondpass review --mode static --diff --base <base-ref> --json [--rules <rules-path>] [--fail-on-findings]
```

## Copy-paste PR workflow

Save this as `.github/workflows/secondpass.yml` in your repository:

```yaml
name: secondpass

on:
  pull_request:

permissions:
  contents: read

jobs:
  secondpass:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0   # the base branch must be available locally
      - uses: AmazingDude/secondpass@main
        with:
          fail-on-findings: "true"
```

Pin `AmazingDude/secondpass` to a release tag or commit SHA for reproducible builds. Pin `actions/checkout` to a full commit SHA if your repository requires pinned actions.

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `rules-path` | `""` | Optional local Semgrep rules file, relative to the repository root. Replaces the bundled rules. |
| `base-ref` | `""` | Git ref to compare the working tree against. When empty, the pull request base branch (`origin/<base>`) is used when it exists locally, otherwise `HEAD`. A branch name that only exists as `origin/<branch>` is resolved automatically. |
| `fail-on-findings` | `"true"` | When `true`, rule matches fail the check with exit code 1 and incomplete coverage fails with exit code 2. When `false`, findings do not fail the check, but incomplete coverage still exits 1. |
| `python-version` | `"3.12"` | Python version used to install and run `secondpass`. |

Use `fetch-depth: 0` (or fetch the base branch) in `actions/checkout`. If the pull request base branch is not available locally, the action logs a warning and compares against `HEAD`, which on a clean checkout usually means no changes are reviewed.

## Outputs

| Output | Description |
| --- | --- |
| `exit-code` | Exit code returned by `secondpass`. |
| `result` | `clean`, `findings`, `inconclusive`, or `error`. |
| `coverage-status` | `coverage_status` from the JSON report (`ok`, `inconclusive`, `not_applicable`), or `unknown` when no report was produced. |
| `base-ref` | The git ref that was actually compared against. |

## Exit codes

With `fail-on-findings: "true"` (the default):

| Exit code | `result` | Meaning |
| --- | --- | --- |
| 0 | `clean` | The scan completed and no active rule matched a changed line. |
| 1 | `findings` | The scan completed and at least one active rule matched a changed line. |
| 2 | `inconclusive` | Coverage is incomplete, for example a changed file was skipped. |
| 2 | `error` | The review could not start, for example the base ref or rules file is invalid. |

The action logs a separate message for findings (exit code 1) and for inconclusive coverage (exit code 2), writes the result to the job summary, and fails the step whenever `secondpass` exits non-zero. An inconclusive scan is never reported as clean.

Without `--fail-on-findings`, a complete scan exits 0 even when rules match, and an incomplete scan exits 1. The `result` output still says `findings` when matches exist.

A result of `clean` only means the selected rules did not match the changed lines. It is not a verdict on the whole change.
