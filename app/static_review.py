"""Keyless Semgrep review for a single local Python file or bounded directory."""

from __future__ import annotations

import re
from collections.abc import Sequence
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any, Literal, TypedDict

from app.multifile import select_python_files
from app.scanner import Finding, ScanError, run_static_scan

_STATIC_SCAN_BATCH_SIZE = 50


class StaticReviewReport(TypedDict):
    mode: Literal["static"]
    path: str
    rules_path: str | None
    coverage_status: Literal["ok", "inconclusive"]
    inconclusive: bool
    finding_count: int
    findings: list[Finding]
    analysis_scope: Literal["single_python_file_static_patterns"]
    persisted: Literal[False]


def _validate_local_paths(items: Sequence[str | Path]) -> None:
    for item in items:
        normalized = str(item).replace("\\", "/")
        if normalized.startswith("//") and not re.match(r"^//\?/[A-Za-z]:/", normalized):
            raise ValueError("Static review requires local paths.")


def _resolve_rules_path(rules_path: str | Path | None) -> Path | None:
    if rules_path is None:
        return None
    selected_rules = Path(rules_path).expanduser().resolve()
    if not selected_rules.is_file():
        raise ValueError("Static rules must be a local file.")
    return selected_rules


def review_static_file(
    path: str | Path, *, rules_path: str | Path | None = None,
) -> StaticReviewReport:
    """Inspect local rules without models; coverage applies only to this scan."""
    inputs: list[str | Path] = [path] if rules_path is None else [path, rules_path]
    _validate_local_paths(inputs)
    target = Path(path).expanduser().resolve()
    if not target.is_file() or target.suffix != ".py":
        raise ValueError("Static review requires one Python file.")
    selected_rules = _resolve_rules_path(rules_path)
    incomplete = False
    try:
        source = selected_rules if selected_rules is not None else files("app").joinpath("static_rules.yml")
        with as_file(source) as rule_file:
            matches = run_static_scan([str(target)], config_path=rule_file)
    except ScanError as exc:
        incomplete = True
        matches = exc.findings
    return {
        "mode": "static", "path": str(target),
        "rules_path": str(selected_rules) if selected_rules is not None else None,
        "coverage_status": "inconclusive" if incomplete else "ok",
        "inconclusive": incomplete, "finding_count": len(matches), "findings": matches,
        "analysis_scope": "single_python_file_static_patterns", "persisted": False,
    }


def review_static_directory(
    directory: str | Path,
    *,
    rules_path: str | Path | None = None,
    max_files: int = 10,
    include_init: bool = False,
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
) -> dict[str, Any]:
    """Inspect local rules across a bounded directory of Python files without models."""
    inputs: list[str | Path] = [directory] if rules_path is None else [directory, rules_path]
    _validate_local_paths(inputs)
    root = Path(directory).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("Static directory review requires a local directory.")
    selected_rules = _resolve_rules_path(rules_path)

    selection = select_python_files(
        root,
        max_files=max_files,
        include_init=include_init,
        include=include,
        exclude=exclude,
    )
    omitted_by_cap = max(0, selection.eligible_count - selection.selected_count)

    scan_failed = False
    matches: list[Finding] = []
    if selection.selected:
        source = selected_rules if selected_rules is not None else files("app").joinpath("static_rules.yml")
        with as_file(source) as rule_file:
            for start in range(0, len(selection.selected), _STATIC_SCAN_BATCH_SIZE):
                batch = selection.selected[start : start + _STATIC_SCAN_BATCH_SIZE]
                try:
                    batch_matches = run_static_scan([str(item) for item in batch], config_path=rule_file)
                except ScanError as exc:
                    scan_failed = True
                    batch_matches = exc.findings
                matches.extend(batch_matches)

    selected_by_resolved = {
        item.resolve(): item.relative_to(root).as_posix() for item in selection.selected
    }
    findings: list[Finding] = []
    for match in matches:
        resolved_match = Path(match["path"]).resolve()
        rel_path = selected_by_resolved.get(resolved_match)
        if rel_path is None:
            continue
        findings.append({**match, "path": rel_path})
    findings.sort(key=lambda item: (item["path"], item["line"], item["rule_id"]))

    suppressed_findings: list[dict[str, Any]] = []
    expired_exceptions: list[dict[str, Any]] = []
    from app.decisions import annotate_findings_with_decisions, load_repo_decisions

    repo_decisions = load_repo_decisions(root)
    if repo_decisions and findings:
        findings, suppressed_findings, expired_exceptions = annotate_findings_with_decisions(
            findings, repo_decisions
        )

    incomplete = scan_failed or selection.capped
    coverage = "inconclusive" if incomplete else "ok" if selection.selected else "not_applicable"
    report: dict[str, Any] = {
        "mode": "static",
        "path": str(root),
        "rules_path": str(selected_rules) if selected_rules is not None else None,
        "coverage_status": coverage,
        "inconclusive": incomplete,
        "scan_failed": scan_failed,
        "analysis_scope": "bounded_directory_static_patterns",
        "max_files": max_files,
        "discovered_count": selection.discovered_count,
        "eligible_count": selection.eligible_count,
        "selected_count": selection.selected_count,
        "selected_files": selection.relative_selected(),
        "capped": selection.capped,
        "omitted_by_cap": omitted_by_cap,
        "skipped_counts": {
            "init": selection.skipped_init_count,
            "trivial": selection.skipped_trivial_count,
            "include": selection.skipped_include_count,
            "exclude": selection.skipped_exclude_count,
            "junk_dirs_pruned": selection.junk_dirs_pruned,
            "omitted_by_cap": omitted_by_cap,
        },
        "finding_count": len(findings),
        "findings": findings,
        "persisted": False,
    }
    if repo_decisions:
        report["suppressed_count"] = len(suppressed_findings)
        report["suppressed_findings"] = suppressed_findings
        report["expired_exceptions"] = expired_exceptions
    return report
