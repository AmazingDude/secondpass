"""Tests for stable finding fingerprints and repo-scoped decision memory."""

from __future__ import annotations

import json
import pytest
from datetime import datetime, timedelta, timezone

from typer.testing import CliRunner

from app.cli import app
from app.decisions import (
    RepoDecision,
    _normalize_repo_path,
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


def test_normalize_repo_path_preserves_hidden_paths():
    assert _normalize_repo_path(".github/workflows/ci.yml") == ".github/workflows/ci.yml"
    assert _normalize_repo_path("./.github/workflows/ci.yml") == ".github/workflows/ci.yml"
    assert _normalize_repo_path(".env.example") == ".env.example"
    assert _normalize_repo_path("./src/app.py") == "src/app.py"
    assert _normalize_repo_path("././src/app.py") == "src/app.py"
    assert _normalize_repo_path("src\\app.py") == "src/app.py"
    assert _normalize_repo_path("/src/app.py") == "src/app.py"


def test_fingerprint_distinguishes_hidden_and_visible_paths():
    hidden = compute_finding_fingerprint(file_path=".github/workflows/ci.yml", rule_id="r", evidence="e")
    visible = compute_finding_fingerprint(file_path="github/workflows/ci.yml", rule_id="r", evidence="e")
    prefixed = compute_finding_fingerprint(file_path="./.github/workflows/ci.yml", rule_id="r", evidence="e")
    assert hidden != visible
    assert hidden == prefixed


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
