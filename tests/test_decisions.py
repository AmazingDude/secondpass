"""Tests for stable finding fingerprints and repo-scoped decision memory."""

from __future__ import annotations

import json
import pytest
from datetime import datetime, timedelta, timezone

from typer.testing import CliRunner

from app.cli import app
from app.decisions import (
    RepoDecision,
    annotate_findings_with_decisions,
    compute_finding_fingerprint,
    load_repo_decisions,
    save_repo_decision,
)
from app.persistence import list_outcomes_for_file, save_verified_outcome
from app.schema import Finding


def test_fingerprint_is_stable_across_path_separators_and_whitespace():
    fp1 = compute_finding_fingerprint(
        file_path="./src\\api\\orders.py",
        rule_id="local.require-timeout.client.fetch",
        evidence="client.fetch(  url  )",
    )
    fp2 = compute_finding_fingerprint(
        file_path="src/api/orders.py",
        rule_id="local.require-timeout.client.fetch",
        evidence="client.fetch( url )",
    )
    assert fp1 == fp2
    assert fp1.startswith("sp-")
    assert len(fp1) == 19


def test_decisions_suppress_active_exceptions_and_resurface_expired_or_revoked(tmp_path):
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    finding = {
        "path": "app/ops.py",
        "line": 12,
        "rule_id": "secondpass.python.subprocess-shell",
        "severity": "ERROR",
        "message": "Avoid shell=True",
        "snippet": "subprocess.run(cmd, shell=True)",
    }
    fp = compute_finding_fingerprint(
        file_path="app/ops.py",
        rule_id="secondpass.python.subprocess-shell",
        evidence="subprocess.run(cmd, shell=True)",
    )

    # 1. Active temporary exception suppresses finding
    save_repo_decision(
        tmp_path,
        RepoDecision(
            fingerprint=fp,
            rule_id="secondpass.python.subprocess-shell",
            file_path="app/ops.py",
            status="temporary_exception",
            reason="Legacy CLI wrapper until Q2 refactor",
            expires_at=now + timedelta(days=30),
        ),
    )
    active, suppressed, expired = annotate_findings_with_decisions(
        [finding], load_repo_decisions(tmp_path), now=now
    )
    assert active == []
    assert len(suppressed) == 1
    assert expired == []

    # 2. After expiry, finding resurfaces and appears in expired_exceptions
    active, suppressed, expired = annotate_findings_with_decisions(
        [finding], load_repo_decisions(tmp_path), now=now + timedelta(days=31)
    )
    assert len(active) == 1
    assert suppressed == []
    assert len(expired) == 1
    assert expired[0]["decision"]["expired"] is True

    # 3. Revoking supersedes the earlier decision while keeping append-only history
    save_repo_decision(
        tmp_path,
        RepoDecision(
            fingerprint=fp,
            rule_id="secondpass.python.subprocess-shell",
            file_path="app/ops.py",
            status="temporary_exception",
            reason="Refactor landed, revoke exemption",
            revoked=True,
        ),
    )
    assert len(load_repo_decisions(tmp_path)) == 2
    active, suppressed, expired = annotate_findings_with_decisions(
        [finding], load_repo_decisions(tmp_path), now=now
    )
    assert len(active) == 1
    assert suppressed == []
    assert expired == []


def test_cli_record_and_list_decisions_roundtrip(tmp_path):
    cli = CliRunner()
    recorded = cli.invoke(
        app,
        [
            "record-decision",
            "--file", "src/payments.py",
            "--rule-id", "local.require-timeout.client.fetch",
            "--snippet", "client.fetch(url)",
            "--status", "temporary_exception",
            "--reason", "Waiting for upstream client timeout parameter",
            "--expires", "2027-06-01",
            "--repo-root", str(tmp_path),
        ],
    )
    assert recorded.exit_code == 0, recorded.output
    assert (tmp_path / ".secondpass-decisions.json").is_file()

    listed = cli.invoke(app, ["list-decisions", "--repo-root", str(tmp_path), "--json"])
    assert listed.exit_code == 0, listed.output
    items = json.loads(listed.stdout)
    assert len(items) == 1
    assert items[0]["status"] == "temporary_exception"
    assert items[0]["file_path"] == "src/payments.py"
    assert items[0]["fingerprint"].startswith("sp-")


def test_sqlite_verified_outcome_stores_fingerprint_status_and_expiry(tmp_path):
    db_path = tmp_path / "test.db"
    expires = datetime(2027, 6, 1, tzinfo=timezone.utc)
    finding = Finding(
        finding_type="command_injection",
        evidence="subprocess.run(cmd, shell=True)",
        confidence=95,
        suggested_fix="Pass argv list with shell=False",
        detection_method="static_rule",
    )
    saved = save_verified_outcome(
        finding,
        accepted=False,
        reason="Temporary migration exception",
        file_path="scripts/deploy.py",
        decision_status="temporary_exception",
        expires_at=expires,
        db_path=db_path,
    )
    assert saved.fingerprint is not None and saved.fingerprint.startswith("sp-")
    assert saved.decision_status == "temporary_exception"
    assert saved.expires_at == expires

    fetched = list_outcomes_for_file("scripts/deploy.py", db_path=db_path)
    assert len(fetched) == 1
    assert fetched[0].fingerprint == saved.fingerprint
    assert fetched[0].decision_status == "temporary_exception"
    assert fetched[0].expires_at == expires


@pytest.mark.parametrize(
    "payload",
    [b"{invalid", b'{"decisions": "invalid"}', b"\xff"],
)
def test_cli_rejects_malformed_decisions(tmp_path, payload):
    path = tmp_path / ".secondpass-decisions.json"
    path.write_bytes(payload)

    cli = CliRunner()

    listed = cli.invoke(
        app,
        ["list-decisions", "--repo-root", str(tmp_path)],
    )
    assert listed.exit_code == 2
    assert path.name in listed.stderr
    assert "invalid" in listed.stderr.lower()

    recorded = cli.invoke(
        app,
        [
            "record-decision",
            "--file", "src/example.py",
            "--rule-id", "local.test",
            "--status", "confirmed",
            "--reason", "Test decision",
            "--repo-root", str(tmp_path),
        ],
    )
    assert recorded.exit_code == 2
    assert path.name in recorded.stderr
    assert "invalid" in recorded.stderr.lower()
    assert path.read_bytes() == payload


def test_atomic_save_preserves_original_on_replace_failure(
    tmp_path, monkeypatch
):
    import os

    decision = RepoDecision(
        fingerprint="sp-example",
        rule_id="local.test",
        file_path="src/example.py",
        status="confirmed",
        reason="Test decision",
    )

    path = save_repo_decision(tmp_path, decision)
    original = path.read_bytes()

    def fail_replace(*args, **kwargs):
        raise OSError("Simulated replacement failure")

    monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(OSError):
        save_repo_decision(tmp_path, decision)

    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


# --- MCP decision tools tests ---


@pytest.mark.parametrize("confirmed", [False, None, "true", 1])
def test_mcp_record_decision_rejects_without_strict_human_confirmation(
    tmp_path, confirmed
):
    from app.mcp_server import record_decision_tool

    raw = record_decision_tool(
        file_path="src/payments.py",
        rule_id="local.require-timeout.client.fetch",
        status="temporary_exception",
        reason="Unconfirmed agent attempt",
        snippet="client.fetch(url)",
        repo_root=str(tmp_path),
        human_confirmed=confirmed,  # type: ignore[arg-type]
    )
    payload = json.loads(raw)
    assert payload["recorded"] is False
    assert "human_confirmed" in payload["error"]
    assert not (tmp_path / ".secondpass-decisions.json").exists()


def test_mcp_record_decision_default_is_unconfirmed(tmp_path):
    from app.mcp_server import record_decision_tool

    payload = json.loads(
        record_decision_tool(
            file_path="src/payments.py",
            rule_id="local.require-timeout.client.fetch",
            status="accepted_risk",
            reason="Omitted confirmation flag",
            repo_root=str(tmp_path),
        )
    )
    assert payload["recorded"] is False
    assert "human_confirmed" in payload["error"]
    assert not (tmp_path / ".secondpass-decisions.json").exists()


def test_mcp_record_and_list_decisions_roundtrip_expiry_and_revoke(tmp_path):
    from app.mcp_server import list_decisions_tool, record_decision_tool

    # Empty repo returns an empty JSON list.
    assert json.loads(list_decisions_tool(str(tmp_path))) == []

    # Active exception.
    active_res = json.loads(
        record_decision_tool(
            file_path="./src\\api\\orders.py",
            rule_id="local.require-timeout.client.fetch",
            status="temporary_exception",
            reason="Waiting for upstream timeout option",
            snippet="client.fetch(  url  )",
            expires="2099-06-01",
            repo_root=str(tmp_path),
            human_confirmed=True,
        )
    )
    assert active_res["recorded"] is True
    assert active_res["file_path"] == "src/api/orders.py"
    assert active_res["expired"] is False
    assert active_res["revoked"] is False
    expected_fp = compute_finding_fingerprint(
        file_path="src/api/orders.py",
        rule_id="local.require-timeout.client.fetch",
        evidence="client.fetch( url )",
    )
    assert active_res["fingerprint"] == expected_fp

    # Expired exception must surface expired=True.
    expired_res = json.loads(
        record_decision_tool(
            file_path="app/ops.py",
            rule_id="secondpass.python.subprocess-shell",
            status="temporary_exception",
            reason="Legacy migration window",
            snippet="subprocess.run(cmd, shell=True)",
            expires="2020-01-01",
            repo_root=str(tmp_path),
            human_confirmed=True,
        )
    )
    assert expired_res["recorded"] is True
    assert expired_res["expired"] is True

    listed = json.loads(list_decisions_tool(str(tmp_path)))
    assert len(listed) == 2
    by_fp = {item["fingerprint"]: item for item in listed}
    assert by_fp[active_res["fingerprint"]]["expired"] is False
    assert by_fp[active_res["fingerprint"]]["revoked"] is False
    assert by_fp[expired_res["fingerprint"]]["expired"] is True
    assert by_fp[expired_res["fingerprint"]]["revoked"] is False

    # Revoke supersedes latest entry while keeping append-only history.
    revoked_res = json.loads(
        record_decision_tool(
            file_path="app/ops.py",
            rule_id="secondpass.python.subprocess-shell",
            status="temporary_exception",
            reason="Refactor merged",
            snippet="subprocess.run(cmd, shell=True)",
            revoke=True,
            repo_root=str(tmp_path),
            human_confirmed=True,
        )
    )
    assert revoked_res["recorded"] is True
    assert revoked_res["revoked"] is True
    assert len(load_repo_decisions(tmp_path)) == 3

    listed_after = json.loads(list_decisions_tool(str(tmp_path)))
    by_fp_after = {item["fingerprint"]: item for item in listed_after}
    assert by_fp_after[expired_res["fingerprint"]]["revoked"] is True


@pytest.mark.parametrize(
    "payload",
    [b"{invalid", b'{"decisions": "invalid"}', b"\xff"],
)
def test_mcp_decisions_reject_malformed_file_without_overwrite(tmp_path, payload):
    from app.mcp_server import list_decisions_tool, record_decision_tool

    path = tmp_path / ".secondpass-decisions.json"
    path.write_bytes(payload)

    listed = json.loads(list_decisions_tool(str(tmp_path)))
    assert "error" in listed
    assert listed["decisions"] == []
    assert path.name in listed["error"]

    recorded = json.loads(
        record_decision_tool(
            file_path="src/example.py",
            rule_id="local.test",
            status="confirmed",
            reason="Test decision",
            repo_root=str(tmp_path),
            human_confirmed=True,
        )
    )
    assert recorded["recorded"] is False
    assert path.name in recorded["error"]
    assert path.read_bytes() == payload


def test_mcp_record_decision_validates_inputs_and_repo_root(tmp_path):
    from app.mcp_server import list_decisions_tool, record_decision_tool

    missing_root = tmp_path / "does-not-exist"
    assert "error" in json.loads(list_decisions_tool(str(missing_root)))
    assert json.loads(
        record_decision_tool(
            file_path="src/a.py",
            rule_id="local.test",
            status="confirmed",
            reason="Valid reason",
            repo_root=str(missing_root),
            human_confirmed=True,
        )
    )["recorded"] is False

    bad_status = json.loads(
        record_decision_tool(
            file_path="src/a.py",
            rule_id="local.test",
            status="ignored",  # type: ignore[arg-type]
            reason="Valid reason",
            repo_root=str(tmp_path),
            human_confirmed=True,
        )
    )
    assert bad_status["recorded"] is False

    blank_reason = json.loads(
        record_decision_tool(
            file_path="src/a.py",
            rule_id="local.test",
            status="confirmed",
            reason="   ",
            repo_root=str(tmp_path),
            human_confirmed=True,
        )
    )
    assert blank_reason["recorded"] is False

    bad_expires = json.loads(
        record_decision_tool(
            file_path="src/a.py",
            rule_id="local.test",
            status="temporary_exception",
            reason="Valid reason",
            expires="not-a-date",
            repo_root=str(tmp_path),
            human_confirmed=True,
        )
    )
    assert bad_expires["recorded"] is False
    assert not (tmp_path / ".secondpass-decisions.json").exists()


def test_mcp_decision_tools_registered_and_strict_over_fastmcp(tmp_path):
    import asyncio

    from mcp.server.fastmcp.exceptions import ToolError

    from app.mcp_server import mcp

    async def _exercise():
        tools = await mcp.list_tools()
        names = {tool.name: tool for tool in tools}
        assert "list_decisions" in names
        assert "record_decision" in names

        record_schema = names["record_decision"].inputSchema
        assert "human_confirmed" in record_schema.get("properties", {})
        assert "human confirmation" in (names["record_decision"].description or "").lower()

        # FastMCP StrictBool rejects coerced string "true".
        with pytest.raises(ToolError):
            await mcp.call_tool(
                "record_decision",
                {
                    "file_path": "src/a.py",
                    "rule_id": "local.test",
                    "status": "confirmed",
                    "reason": "Coercion check",
                    "repo_root": str(tmp_path),
                    "human_confirmed": "true",
                },
            )
        assert not (tmp_path / ".secondpass-decisions.json").exists()

        # Valid confirmed call succeeds and surfaces through list_decisions.
        saved_result = await mcp.call_tool(
            "record_decision",
            {
                "file_path": "src/a.py",
                "rule_id": "local.test",
                "status": "temporary_exception",
                "reason": "Confirmed by human reviewer",
                "expires": "2020-01-01",
                "repo_root": str(tmp_path),
                "human_confirmed": True,
            },
        )
        saved_blocks = saved_result[0] if isinstance(saved_result, tuple) else saved_result
        saved = json.loads(saved_blocks[0].text)
        assert saved["recorded"] is True
        assert saved["expired"] is True

        listed_result = await mcp.call_tool(
            "list_decisions",
            {"repo_root": str(tmp_path)},
        )
        listed_blocks = listed_result[0] if isinstance(listed_result, tuple) else listed_result
        listed = json.loads(listed_blocks[0].text)
        assert len(listed) == 1
        assert listed[0]["fingerprint"] == saved["fingerprint"]
        assert listed[0]["expired"] is True

    asyncio.run(_exercise())


def test_mcp_decision_tools_stay_keyless_and_isolated(tmp_path):
    import subprocess
    import sys

    (tmp_path / ".env").write_text("SECONDPASS_TEST_SENTINEL=should-not-load\n", encoding="utf-8")

    code = f"""
import json, os, sys
from pathlib import Path
from app.mcp_server import list_decisions_tool, record_decision_tool
repo = Path({str(tmp_path)!r})
assert json.loads(list_decisions_tool(str(repo))) == []
res = json.loads(record_decision_tool(
    file_path="src/a.py",
    rule_id="local.test",
    status="confirmed",
    reason="Keyless check",
    repo_root=str(repo),
    human_confirmed=True,
))
assert res["recorded"] is True
assert "SECONDPASS_TEST_SENTINEL" not in os.environ
forbidden = ("app.agent", "app.persistence", "chromadb", "openai", "sqlite3", "tavily")
loaded = [m for m in forbidden if m in sys.modules]
assert not loaded, f"Unexpected heavy/provider imports: {{loaded}}"
"""
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
