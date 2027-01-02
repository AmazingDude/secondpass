"""MCP server exposing secondpass review and repo decision memory tools.

IMPORTANT for Cursor: do NOT run this manually in a terminal while Cursor MCP
is enabled — Cursor spawns its own stdio process. A second instance can look
“stuck” and get disabled.

Run only for debugging / Inspector:

    python -m app.mcp_server
"""

from __future__ import annotations

import json
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings
from pydantic import StrictBool, ValidationError

from app.decisions import DecisionStatus


def _create_server() -> FastMCP:
    # FastMCP v1 reads a cwd .env even for stdio discovery. Its constructor
    # does not expose pydantic-settings' env_file option.
    previous = Settings.model_config["env_file"]
    try:
        Settings.model_config["env_file"] = None
        return FastMCP("secondpass", instructions=_INSTRUCTIONS)
    finally:
        Settings.model_config["env_file"] = previous


_INSTRUCTIONS = (
    "Executable code-review memory and policy guardrails for coding agents. "
    "Call review_code with mode=static (no model key required) on a Python file "
    "or with diff=true to check tracked working-tree Python changes against HEAD, "
    "optionally passing rules_path to a local Semgrep rule file. "
    "Assisted mode (default) runs Semgrep + LLM logic review and can take 30-120s. "
    "Call list_decisions (keyless) to inspect active, expired, and revoked repo "
    "decisions in .secondpass-decisions.json before suggesting fixes. "
    "Never call record_decision unless a human user has explicitly confirmed the "
    "decision and pass human_confirmed=true."
)
mcp = _create_server()


def _json_report(report: dict[str, Any] | list[Any]) -> str:
    """Serialize structured MCP tool output as JSON text."""
    return json.dumps(report, indent=2, default=str, ensure_ascii=False)


def _resolve_repo_root(repo_root: str) -> Path:
    if not isinstance(repo_root, str) or not repo_root.strip():
        raise ValueError("repo_root must be a non-empty directory path.")
    resolved = Path(repo_root).expanduser().resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(f"repo_root directory does not exist: {resolved}")
    return resolved


def _parse_expires_utc(expires: str | None) -> datetime | None:
    if expires is None:
        return None
    raw = expires.strip()
    if not raw:
        raise ValueError("expires must be YYYY-MM-DD or ISO-8601 when provided.")
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@mcp.tool(name="review_code")
def review_code_tool(
    path: str | None = None,
    diff: bool = False,
    memory_enabled: bool = True,
    mode: Literal["assisted", "static"] = "assisted",
    rules_path: str | None = None,
) -> str:
    """Run secondpass security review and return a structured JSON report.

    Use this when you need a personal security pass over code: Semgrep scan,
    optional memory of past lessons, optional web context, and an LLM explanation/fix.
    Set memory_enabled=false to skip lesson indexing and retrieval.

    Use mode="static" without provider credentials, dotenv, lesson memory or web
    access. Pass a Python path to scan one file, or set diff=true (omit path) to
    scan tracked working-tree Python changes against HEAD. An optional
    rules_path selects a local Semgrep file instead of bundled rules. Static
    mode ignores memory_enabled, accepts either path or diff=true (not both),
    and returns raw rule matches with coverage_status/inconclusive for the
    selected scan, analysis_scope and persisted=false. No no_issues or confidence
    gate is inferred; zero matches only means the selected rules did not match.
    Static results are not saved to history. Assisted mode remains the default;
    rules_path is only supported in static mode.

    Modes (mutually exclusive):
    - path mode: pass `path` to a file or directory (absolute or relative).
    - diff mode: set `diff=true` (omit path) to review the current git repo's
      staged changes, or unstaged if nothing is staged. Whole files are scanned;
      only findings on changed lines are reported.

    Do not pass both a path and diff=true.

    This call is slow (often 30–120 seconds). Prefer a single file path for tests.

    Assisted mode returns JSON with ReviewResult + GateResult, accepted[] and needs_review[]
    enriched with scan detail, memory/web context, explanation and suggested fix,
    plus provider metadata. ``findings`` remains an alias for accepted findings.
    A clean review has finding_count=0, empty buckets, and no_issues=true.
    """
    if mode == "static":
        try:
            if diff and path:
                raise ValueError("Pass either path or diff=true, not both.")
            if diff:
                from app.static_diff import review_static_diff

                rules = Path(rules_path) if rules_path is not None else None
                return _json_report(review_static_diff(rules=rules, max_files=10))
            if not path:
                raise ValueError("Static mode requires a file path or diff=true.")
            from app.static_review import review_static_file

            return _json_report(review_static_file(path, rules_path=rules_path))
        except Exception:  # noqa: BLE001 — keep errors safe and the MCP process alive
            if diff and not path:
                analysis_scope = "tracked_working_tree_vs_head_finding_start_lines"
                error = (
                    "Static diff review could not run. Check the git repository, "
                    "local rules and Semgrep installation."
                )
            else:
                analysis_scope = "single_python_file_static_patterns"
                error = "Static review could not run. Check the Python file, local rules and Semgrep installation."
            return _json_report({
                "mode": "static", "coverage_status": "inconclusive", "inconclusive": True,
                "finding_count": 0, "findings": [],
                "analysis_scope": analysis_scope, "persisted": False,
                "error": error,
            })
    if mode != "assisted" or rules_path is not None:
        return _json_report({
            "error": "Use mode=assisted or mode=static; rules_path requires mode=static.",
            "coverage_status": "inconclusive", "inconclusive": True,
            "finding_count": 0, "findings": [],
        })

    # Assisted-only setup keeps discovery and static calls free of provider keys.
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    from app.agent import review_changed_files, review_code
    from app.gitdiff import GitDiffError, collect_diff_selection
    from app.scanner import ScanError

    if diff and path:
        return _json_report(
            {
                "error": (
                    "Pass either path=... or diff=true, not both. "
                    "path reviews a specific file/dir; diff reviews git changes."
                ),
                "finding_count": 0,
                "findings": [],
            }
        )
    if not diff and not path:
        return _json_report(
            {
                "error": (
                    "Provide path to a file/directory, or set diff=true "
                    "for git changes."
                ),
                "finding_count": 0,
                "findings": [],
            }
        )

    try:
        if diff:
            selection = collect_diff_selection()
            if not selection.files:
                return _json_report(
                    {
                        "path": f"git diff ({selection.mode})",
                        "diff_mode": selection.mode,
                        "changed_files": [],
                        "finding_count": 0,
                        "findings": [],
                        "message": (
                            f"No {selection.mode} changes to review. "
                            "Stage files (git add) or edit something first."
                        ),
                    }
                )
            report = review_changed_files(
                selection.files,
                mode=selection.mode,
                memory_enabled=memory_enabled,
            )
        else:
            target = Path(path).expanduser()
            if not target.exists():
                raise FileNotFoundError(f"Path does not exist: {target}")
            report = review_code(str(target.resolve()), memory_enabled=memory_enabled)
    except (ScanError, GitDiffError, FileNotFoundError, ValueError) as exc:
        return _json_report({"error": str(exc), "finding_count": 0, "findings": []})
    except Exception as exc:  # noqa: BLE001 — keep MCP process alive on unexpected errors
        return _json_report(
            {
                "error": str(exc),
                "error_type": type(exc).__name__,
                "traceback": traceback.format_exc(),
                "finding_count": 0,
                "findings": [],
            }
        )

    return _json_report(report)


@mcp.tool(name="list_decisions")
def list_decisions_tool(repo_root: str = ".") -> str:
    """List latest active, expired, and revoked repo decisions from .secondpass-decisions.json.

    Keyless and local-only: does not read .env, call any LLM provider, or
    initialize SQLite or ChromaDB. Returns a JSON list where each entry
    includes explicit ``expired`` and ``revoked`` booleans so coding agents can
    inspect exceptions and surface expired exemptions for re-review before
    suggesting fixes.

    If ``repo_root`` is invalid or ``.secondpass-decisions.json`` is malformed,
    returns a JSON error object with ``error`` and ``decisions: []``.
    """
    from app.decisions import (
        DecisionsFileError,
        load_repo_decisions,
        resolve_latest_decisions,
    )

    try:
        root = _resolve_repo_root(repo_root)
        decisions = list(resolve_latest_decisions(load_repo_decisions(root)).values())
    except (DecisionsFileError, ValueError, OSError) as exc:
        return _json_report({"error": str(exc), "decisions": []})

    return _json_report(
        [
            {
                **item.model_dump(mode="json"),
                "expired": item.is_expired(),
            }
            for item in decisions
        ]
    )


@mcp.tool(name="record_decision")
def record_decision_tool(
    file_path: str,
    rule_id: str,
    status: DecisionStatus,
    reason: str,
    snippet: str = "",
    expires: str | None = None,
    revoke: bool = False,
    repo_root: str = ".",
    human_confirmed: StrictBool = False,
) -> str:
    """Record a fingerprinted human decision in .secondpass-decisions.json.

    IMPORTANT — HUMAN CONFIRMATION REQUIRED: Coding agents must NEVER silently
    approve, suppress, or revoke findings on their own. Always ask the human
    user to confirm the exact file, rule, status, reason, and optional expiry
    first, and only call this tool with ``human_confirmed=true`` after they
    explicitly approve.

    Keyless and local-only: does not read .env, call any LLM provider, or
    initialize SQLite or ChromaDB. Reuses the same line-independent fingerprint
    (``sp-...``) and append-only atomic storage as ``secondpass record-decision``.
    """
    from app.decisions import (
        DecisionsFileError,
        RepoDecision,
        compute_finding_fingerprint,
        save_repo_decision,
    )

    if type(human_confirmed) is not bool or not human_confirmed:
        return _json_report(
            {
                "error": (
                    "human_confirmed must be explicitly set to true after asking "
                    "the user to confirm this decision. No changes were written."
                ),
                "recorded": False,
            }
        )

    try:
        root = _resolve_repo_root(repo_root)
        parsed_expires = _parse_expires_utc(expires)
        normalized_rule = rule_id.strip() if isinstance(rule_id, str) else ""
        normalized_reason = reason.strip() if isinstance(reason, str) else ""
        normalized_path = (
            file_path.replace("\\", "/").lstrip("./")
            if isinstance(file_path, str)
            else ""
        )
        fingerprint = compute_finding_fingerprint(
            file_path=file_path if isinstance(file_path, str) else "",
            rule_id=normalized_rule,
            evidence=snippet,
        )
        decision = RepoDecision(
            fingerprint=fingerprint,
            rule_id=normalized_rule,
            file_path=normalized_path,
            status=status,
            reason=normalized_reason,
            expires_at=parsed_expires,
            revoked=revoke,
        )
        saved_path = save_repo_decision(root, decision)
    except ValidationError as exc:
        return _json_report(
            {
                "error": f"Invalid decision: {exc}",
                "recorded": False,
            }
        )
    except (DecisionsFileError, ValueError, OSError) as exc:
        return _json_report({"error": str(exc), "recorded": False})

    return _json_report(
        {
            "recorded": True,
            "fingerprint": decision.fingerprint,
            "rule_id": decision.rule_id,
            "file_path": decision.file_path,
            "status": decision.status,
            "reason": decision.reason,
            "expires_at": (
                decision.expires_at.isoformat() if decision.expires_at else None
            ),
            "revoked": decision.revoked,
            "expired": decision.is_expired(),
            "path": str(saved_path),
        }
    )


def main() -> None:
    """Start the MCP server on stdio (default transport)."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
