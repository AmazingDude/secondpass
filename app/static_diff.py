"""Keyless review of new-side lines in tracked or staged Python changes against a git ref."""

from __future__ import annotations

import re
import subprocess
import tempfile
from importlib.resources import as_file, files
from pathlib import Path

from app.scanner import Finding, ScanError, run_static_scan

_HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_MAX_BYTES = 1024 * 1024
_REGULAR_MODES = {"100644", "100755"}


def _git(cwd: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "--literal-pathspecs", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=15,
        check=False,
    )
    if result.returncode:
        raise ValueError("Git could not read this checkout. Use a repository with a valid base commit.")
    return result.stdout


def _names(raw: bytes) -> list[str]:
    return [part.decode("utf-8") for part in raw.split(b"\0") if part]


def _staged_entries(root: Path) -> dict[str, tuple[str, str | None]]:
    """Mode and blob ID of every path in the index. An unmerged path has no single blob."""
    entries: dict[str, tuple[str, str | None]] = {}
    for entry in _names(_git(root, "ls-files", "--stage", "-z")):
        info, name = entry.split("\t", 1)
        mode, blob, stage = info.split(" ")
        entries[name] = (mode, blob if stage == "0" else None)
    return entries


def _validate_local_rules(rules: Path | None) -> Path | None:
    if rules is None:
        return None
    normalized = str(rules).replace("\\", "/")
    if normalized.startswith("//") and not re.match(r"^//\?/[A-Za-z]:/", normalized):
        raise ValueError("Use a local rules file.")
    resolved = rules.expanduser().resolve()
    if not resolved.is_file():
        raise ValueError("Static rules must be a local file.")
    return resolved


def review_static_diff(
    *,
    rules: Path | None,
    max_files: int,
    base_ref: str = "HEAD",
    staged: bool = False,
) -> dict:
    """Review changed lines of the working tree, or only what is staged for the next commit."""
    if not staged:
        return _review(rules=rules, max_files=max_files, base_ref=base_ref, scratch=None)
    if base_ref != "HEAD":
        raise ValueError("Staged changes are compared with HEAD only.")
    # The scanner reads files, so it gets copies of the staged blobs and never the working tree.
    with tempfile.TemporaryDirectory(prefix="secondpass-") as scratch:
        return _review(
            rules=rules, max_files=max_files, base_ref=base_ref, scratch=Path(scratch).resolve()
        )


def _review(*, rules: Path | None, max_files: int, base_ref: str, scratch: Path | None) -> dict:
    if not base_ref or base_ref.startswith("-") or "\x00" in base_ref:
        raise ValueError("Invalid git base ref.")
    resolved_rules = _validate_local_rules(rules)

    cwd = Path.cwd()
    root = Path(_git(cwd, "rev-parse", "--show-toplevel").decode("utf-8").rstrip("\r\n")).resolve()
    head = _git(root, "rev-parse", "--verify", f"{base_ref}^{{commit}}").decode("ascii").strip()
    diff_args = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")
    diff_filter = "--diff-filter=ACMRTD"
    index: dict[str, tuple[str, str | None]] = {}
    if scratch is not None:
        diff_args += ("--cached",)
        diff_filter += "U"
        index = _staged_entries(root)
    source = root if scratch is None else scratch
    names = _names(_git(root, *diff_args, "--name-only", "-z", diff_filter, head, "--"))
    untracked = _names(_git(root, "ls-files", "--others", "--exclude-standard", "-z"))
    omitted = sum(Path(name).suffix == ".py" for name in untracked)
    skipped: list[dict[str, str]] = []
    targets: dict[Path, tuple[str, list[tuple[int, int]], bytes]] = {}
    candidates = [name for name in names if Path(name).suffix == ".py"]
    for name in candidates:
        path = source / name
        if not path.is_relative_to(source) or path.resolve() != path:
            skipped.append({"path": name, "reason": "not a regular in-repo path"})
            continue
        missing = not path.exists() if scratch is None else name not in index
        if missing:
            skipped.append({"path": name, "reason": "deleted"})
            continue
        blob = None
        if scratch is not None:
            mode, blob = index[name]
            if blob is None:
                skipped.append({"path": name, "reason": "unresolved merge conflict"})
                continue
            if mode not in _REGULAR_MODES:
                skipped.append({"path": name, "reason": "not a regular in-repo path"})
                continue
            too_large = int(_git(root, "cat-file", "-s", blob)) > _MAX_BYTES
        else:
            too_large = not path.is_file() or path.stat().st_size > _MAX_BYTES
        if too_large:
            skipped.append({"path": name, "reason": "not a regular file under 1 MiB"})
            continue
        if len(targets) >= max_files:
            skipped.append({"path": name, "reason": "file limit reached"})
            continue
        try:
            if blob is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as copy:  # never replace another staged file, e.g. a.py and A.py
                    copy.write(_git(root, "cat-file", "blob", blob))
            before = path.read_bytes()
            patch = _git(root, *diff_args, "--unified=0", head, "--", name)
        except OSError:
            skipped.append({"path": name, "reason": "could not read the file"})
            continue
        ranges = []
        for line in patch.splitlines():
            match = _HUNK.match(line)
            if match:
                start, length = int(match[1]), int(match[2] or b"1")
                if length:
                    ranges.append((start, start + length - 1))
        if ranges:
            targets[path] = (name, ranges, before)
        else:
            reason = "no added lines" if b"\0" not in before and b"Binary files " not in patch else "binary file"
            skipped.append({"path": name, "reason": reason})

    findings: list[Finding] = []
    incomplete = any(x["reason"] not in {"deleted", "no added lines"} for x in skipped)
    selected_rules = resolved_rules if resolved_rules is not None else files("app").joinpath("static_rules.yml")
    matches: list[Finding] = []
    if targets:
        try:
            with as_file(selected_rules) as config:
                matches = run_static_scan(
                    [str(path) for path in targets], config_path=config, project_root=scratch
                )
        except ScanError as exc:
            incomplete = True
            matches = exc.findings

    changed_during_scan = set()
    index_now = _staged_entries(root) if scratch is not None and targets else index
    for path, (name, _, before) in targets.items():
        try:
            stable = path.resolve() == path and path.stat().st_size <= _MAX_BYTES and path.read_bytes() == before
            stable = stable and index_now.get(name) == index.get(name)
        except OSError:
            stable = False
        if not stable:
            changed_during_scan.add(path)
            skipped.append({"path": name, "reason": "file changed during review; rerun"})
            incomplete = True
    for finding in matches:
        path = Path(finding["path"]).resolve()
        if path not in targets or path in changed_during_scan:
            continue
        name, ranges, _ = targets[path]
        if any(lo <= finding["line"] <= hi for lo, hi in ranges):
            findings.append({**finding, "path": name})
    findings.sort(key=lambda item: (item["path"], item["line"], item["rule_id"]))

    # Optional repo-committed decision memory (.secondpass-decisions.json)
    suppressed_findings: list[dict] = []
    expired_exceptions: list[dict] = []
    from app.decisions import (
        REPO_DECISIONS_RELPATH,
        annotate_findings_with_decisions,
        load_repo_decisions,
    )

    if scratch is not None:
        mode, blob = index.get(REPO_DECISIONS_RELPATH.as_posix(), ("", None))
        if blob is not None and mode in _REGULAR_MODES:
            (scratch / REPO_DECISIONS_RELPATH).write_bytes(_git(root, "cat-file", "blob", blob))
    repo_decisions = load_repo_decisions(source)
    if repo_decisions and findings:
        findings, suppressed_findings, expired_exceptions = annotate_findings_with_decisions(
            findings, repo_decisions
        )

    coverage = "inconclusive" if incomplete else "ok" if targets else "not_applicable"
    report: dict = {
        "mode": "static",
        "analysis_scope": (
            "tracked_working_tree_vs_head_finding_start_lines"
            if scratch is None
            else "staged_index_vs_head_finding_start_lines"
        ),
        "coverage_status": coverage,
        "inconclusive": incomplete,
        "base_ref": base_ref,
        "head": head,
        "rules_path": str(resolved_rules) if resolved_rules is not None else None,
        "selected_files": [name for name, _, _ in targets.values()],
        "untracked_python_omitted": omitted,
        "skipped_files": skipped,
        "finding_count": len(findings),
        "findings": findings,
        "persisted": False,
    }
    if repo_decisions:
        report["suppressed_count"] = len(suppressed_findings)
        report["suppressed_findings"] = suppressed_findings
        report["expired_exceptions"] = expired_exceptions
    return report
