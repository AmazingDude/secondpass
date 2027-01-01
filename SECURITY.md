# Security Policy

## Supported Versions

Security fixes are applied to the latest commit on `main` and the most recent
tagged release.

| Version | Supported |
| --- | --- |
| `main` / latest release | Yes |
| Older releases | No |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report vulnerabilities privately through GitHub's private vulnerability
reporting flow:

1. Go to the **Security** tab of `AmazingDude/secondpass`.
2. Click **Report a vulnerability** to open a private Security Advisory.

We aim to acknowledge new private reports within 48-72 hours. Please note that
this is a community open-source project and does not offer a paid bug bounty
program.

Please include:
- A clear description of the issue and affected component (CLI, MCP server,
  rule parser, API, dashboard, or GitHub Actions workflow).
- Minimal steps to reproduce (or a safe proof-of-concept fixture).
- Impact assessment and any suggested mitigation.

## Scope Notes

### In Scope
- Command, argument, or path injection in the CLI, git diff helpers, Semgrep
  runner, or GitHub Actions workflows.
- Code execution via untrusted local rule files, examples, `.secondpass.yml`,
  `.secondpass-decisions.json`, or repository documents (all must be parsed as
  data only).
- Keyless static isolation bypasses (reading `.env`, contacting external
  networks, or initializing LLM/DB backends during `--mode static`).
- Bypassing explicit human confirmation on MCP decision writes.
- Local API/dashboard input validation, SQL injection, or XSS vulnerabilities.

### Out of Scope
- Generic LLM prompt-injection behavior inside a user's own host model or
  optional BYOK LLM provider without a concrete `secondpass` code defect.
- Theoretical reports or automated scanner output without a reproducible PoC.
- Multi-tenant authentication issues on the optional FastAPI server and React
  dashboard, which are intended for local `127.0.0.1` use only.

For contributor and maintainer PR security gates, see
[docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md).
