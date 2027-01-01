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

Please include:
- A clear description of the issue and affected component (CLI, MCP server,
  rule parser, API, or dashboard).
- Minimal steps to reproduce (or a safe proof-of-concept fixture).
- Impact assessment and any suggested mitigation.

## Scope Notes

- `secondpass` executes local static analysis via Semgrep and (in optional
  assisted mode) sends code snippets to your configured LLM provider.
- Local rule files, examples, and repository documents are treated as untrusted
  data and must never be executed as Python code.
- The optional FastAPI server and React dashboard are intended for local use
  only and do not include hosted authentication.
