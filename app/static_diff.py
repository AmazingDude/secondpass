"""Keyless review of new-side lines in tracked Python changes against HEAD."""

from __future__ import annotations

import re
import subprocess
from importlib.resources import as_file, files
from pathlib import Path

from app.scanner import Finding, ScanError, run_static_scan

_HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_MAX_BYTES = 1024 * 1024


def _git(cwd: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "--literal-pathspecs", *args], cwd=cwd,
        stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False,
    )
    if result.returncode:
        raise ValueError("Git could not read this checkout. Use a repository with a HEAD commit.")
    return result.stdout


def _names(raw: bytes) -> list[str]:
    return [part.decode("utf-8") for part in raw.split(b"\0") if part]


def review_static_diff(*, rules: Path | None, max_files: int) -> dict:
    cwd = Path.cwd()
    root = Path(_git(cwd, "rev-parse", "--show-toplevel").decode("utf-8").rstrip("\r\n")).resolve()
    head = _git(root, "rev-parse", "HEAD").decode("ascii").strip()
    diff_args = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")
    names = _names(_git(root, *diff_args, "--name-only", "-z", "--diff-filter=ACMRTD", head, "--"))
    untracked = _names(_git(root, "ls-files", "--others", "--exclude-standard", "-z"))
    omitted = sum(Path(name).suffix == ".py" for name in untracked)
    skipped: list[dict[str, str]] = []
    targets: dict[Path, tuple[str, list[tuple[int, int]], bytes]] = {}
    candidates = [name for name in names if Path(name).suffix == ".py"]
    for name in candidates:
        path = root / name
        if not path.is_relative_to(root) or path.resolve() != path:
            skipped.append({"path": name, "reason": "not a regular in-repo path"})
            continue
        if not path.exists():
            skipped.append({"path": name, "reason": "deleted"})
            continue
        if not path.is_file() or path.stat().st_size > _MAX_BYTES:
            skipped.append({"path": name, "reason": "not a regular file under 1 MiB"})
            continue
        if len(targets) >= max_files:
            skipped.append({"path": name, "reason": "file limit reached"})
            continue
        try:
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
    selected_rules = rules if rules is not None else files("app").joinpath("static_rules.yml")
    if rules is not None and str(rules).replace("\\", "/").startswith("//"):
        raise ValueError("Use a local rules file.")
    matches: list[Finding] = []
    if targets:
        try:
            with as_file(selected_rules) as config:
                matches = run_static_scan([str(path) for path in targets], config_path=config)
        except ScanError as exc:
            incomplete = True
            matches = exc.findings

    changed_during_scan = set()
    for path, (name, _, before) in targets.items():
        try:
            stable = path.resolve() == path and path.stat().st_size <= _MAX_BYTES and path.read_bytes() == before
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

    coverage = "inconclusive" if incomplete else "ok" if targets else "not_applicable"
    return {
        "mode": "static",
        "analysis_scope": "tracked_working_tree_vs_head_finding_start_lines",
        "coverage_status": coverage,
        "inconclusive": incomplete,
        "head": head,
        "rules_path": str(rules) if rules is not None else None,
        "selected_files": [name for name, _, _ in targets.values()],
        "untracked_python_omitted": omitted,
        "skipped_files": skipped,
        "finding_count": len(findings),
        "findings": findings,
        "persisted": False,
    }
