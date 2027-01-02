"""Lightweight anti-drift guards for CLI docs, MCP schema, and workflow SHA pins."""

from __future__ import annotations

import inspect
import re
from pathlib import Path

from typer.testing import CliRunner

from app.cli import app

REPO_ROOT = Path(__file__).resolve().parent.parent
_WORKFLOW_USES_RE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)")
_SHA_PIN_RE = re.compile(r"^[^@]+@[0-9a-f]{40}$")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")


def _plain(text: str) -> str:
    return _ANSI_RE.sub("", text)


def test_readme_documents_keyless_cli_commands_and_flags() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    runner = CliRunner()
    env = {"NO_COLOR": "1", "TERM": "dumb"}

    root_help = runner.invoke(app, ["--help"], env=env)
    assert root_help.exit_code == 0, root_help.output
    root_text = _plain(root_help.output)
    for command in ("review", "rule-draft", "record-decision", "list-decisions", "doctor"):
        assert command in root_text, f"Missing CLI command in --help: {command}"
        assert f"secondpass {command}" in readme, f"README.md missing documented command: {command}"

    review_help = runner.invoke(app, ["review", "--help"], env=env)
    assert review_help.exit_code == 0, review_help.output
    review_text = _plain(review_help.output)
    for flag in ("--mode", "--diff", "--base", "--staged", "--rules", "--json", "--fail-on-findings"):
        assert flag in review_text, f"Missing CLI flag in review --help: {flag}"
        assert flag in readme, f"README.md missing documented flag: {flag}"


def test_mcp_review_code_signature_matches_documented_params() -> None:
    from app.mcp_server import review_code_tool

    params = set(inspect.signature(review_code_tool).parameters)
    expected = {"path", "diff", "memory_enabled", "mode", "rules_path"}
    assert expected.issubset(params), f"Unexpected review_code_tool params: {params}"


def test_github_workflows_pin_third_party_actions_to_full_commit_shas() -> None:
    workflows_dir = REPO_ROOT / ".github" / "workflows"
    workflow_files = sorted(workflows_dir.glob("*.yml"))
    assert workflow_files, "Expected at least one GitHub Actions workflow."

    unpinned: list[str] = []
    for wf in workflow_files:
        for lineno, line in enumerate(wf.read_text(encoding="utf-8").splitlines(), start=1):
            match = _WORKFLOW_USES_RE.match(line)
            if not match:
                continue
            ref = match.group(1).strip("'\"")
            if ref.startswith("./"):
                continue
            if not _SHA_PIN_RE.match(ref):
                unpinned.append(f"{wf.name}:{lineno}: {ref}")

    assert not unpinned, f"Unpinned GitHub Actions references found: {unpinned}"
