"""Pure Markdown formatting for keyless static review reports."""

from __future__ import annotations

import re
from collections.abc import Mapping
from html import escape
from typing import Any


def _text(value: object) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value))
    text = escape(text, quote=False)
    return re.sub(r"([\\`*_~\[\]|])", r"\\\1", text)


def _finding_line(finding: Mapping[str, Any]) -> str:
    location = _text(f"{finding['path']}:{finding['line']}")
    severity = _text(finding["severity"])
    rule = _text(finding["rule_id"])
    message = _text(finding["message"])

    line = f"- **{location}** — {severity} — {rule}: {message}"

    if finding.get("fingerprint"):
        line += f" (fingerprint: {_text(finding['fingerprint'])})"

    return line


def format_static_markdown(report: Mapping[str, Any]) -> str:
    """Render a static report without running scans or accessing external state."""
    coverage = report["coverage_status"]

    lines = [
        "# SecondPass static review",
        "",
        f"**Coverage:** {coverage}",
        f"**Findings:** {report['finding_count']}",
        f"**Suppressed decisions:** {report.get('suppressed_count', 0)}",
        "",
    ]

    if coverage == "inconclusive":
        lines.extend([
            "> **Warning:** Coverage is incomplete.",
            "> The reported findings are not a complete result.",
            "",
        ])
    elif coverage == "not_applicable":
        lines.extend([
            "> **Warning:** No applicable Python changes were reviewed.",
            "",
        ])

    lines.extend(["## Findings", ""])

    findings = report["findings"]

    if findings:
        lines.extend(_finding_line(finding) for finding in findings)
    else:
        lines.append("No findings were reported by the selected rules.")

    expired = report.get("expired_exceptions", [])

    if expired:
        lines.extend(["", "## Expired exceptions requiring re-review", ""])

        for finding in expired:
            decision = finding.get("decision", {})
            lines.append(_finding_line(finding))

            if decision.get("expires_at"):
                lines.append(
                    f"  - Expired: {_text(decision['expires_at'])}"
                )

            if decision.get("reason"):
                lines.append(
                    f"  - Reason: {_text(decision['reason'])}"
                )

    skipped = report.get("skipped_files", [])

    if skipped:
        lines.extend(["", "## Skipped files", ""])

        for item in skipped:
            lines.append(
                f"- {_text(item['path'])}: {_text(item['reason'])}"
            )

    omitted_by_cap = report.get("omitted_by_cap", 0)

    if omitted_by_cap:
        lines.extend([
            "",
            f"**Eligible Python files omitted by --max-files cap:** {omitted_by_cap}",
        ])

    omitted = report.get("untracked_python_omitted", 0)

    if omitted:
        lines.extend([
            "",
            f"**Untracked Python files omitted:** {omitted}",
        ])

    lines.extend([
        "",
        "Only local static rules were run. "
        "This is not a verdict on the whole change.",
    ])

    return "\n".join(lines) + "\n"
