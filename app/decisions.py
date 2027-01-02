"""Stable finding fingerprints and repo-scoped decision memory.

This module intentionally uses only the Python standard library and Pydantic so
keyless static CLI/MCP paths can evaluate versioned repo decisions without
loading LLM providers, ChromaDB, or SQLite.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

DecisionStatus = Literal[
    "confirmed",
    "false_positive",
    "accepted_risk",
    "temporary_exception",
]

SUPPRESSING_STATUSES: frozenset[str] = frozenset(
    {"false_positive", "accepted_risk", "temporary_exception"}
)

REPO_DECISIONS_RELPATH = Path(".secondpass-decisions.json")


class DecisionsFileError(ValueError):
    """A repository decisions file contains invalid data."""


def _normalize_repo_path(path: str) -> str:
    normalized = path.replace("\\", "/").lstrip("/")
    while normalized.startswith("./"):
        normalized = normalized[2:].lstrip("/")
    return normalized


def _normalize_snippet(text: str) -> str:
    return " ".join((text or "").split())


def compute_finding_fingerprint(
    *,
    file_path: str,
    rule_id: str,
    evidence: str = "",
) -> str:
    """Compute a stable, line-number-independent finding fingerprint.

    Uses normalized repo-relative file path, rule/finding type, and normalized
    snippet/evidence text so inserting unrelated lines above a finding does not
    invalidate an existing human decision.
    """
    canonical = "\x1f".join(
        [
            _normalize_repo_path(file_path),
            (rule_id or "").strip(),
            _normalize_snippet(evidence),
        ]
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"sp-{digest}"


class RepoDecision(BaseModel):
    """One human-reviewed decision tied to a stable finding fingerprint."""

    fingerprint: str = Field(min_length=3)
    rule_id: str = Field(min_length=1)
    file_path: str = Field(min_length=1)
    status: DecisionStatus
    reason: str = Field(min_length=1)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    expires_at: datetime | None = None
    revoked: bool = False

    def is_expired(self, now: datetime | None = None) -> bool:
        if self.expires_at is None:
            return False
        current = now or datetime.now(timezone.utc)
        expires = self.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return current >= expires

    def is_active_suppression(self, now: datetime | None = None) -> bool:
        if self.revoked:
            return False
        if self.status not in SUPPRESSING_STATUSES:
            return False
        return not self.is_expired(now)


class RepoDecisionsFile(BaseModel):
    schema_version: Literal[1] = 1
    decisions: list[RepoDecision] = Field(default_factory=list)


def decisions_file_path(repo_root: Path) -> Path:
    return repo_root / REPO_DECISIONS_RELPATH


def load_repo_decisions(repo_root: Path) -> list[RepoDecision]:
    """Load decisions from ``<repo_root>/.secondpass-decisions.json`` if present."""
    path = decisions_file_path(repo_root)
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8")
        parsed = RepoDecisionsFile.model_validate_json(raw)
    except (UnicodeDecodeError, ValidationError) as exc:
        raise DecisionsFileError(
            f"{path.name} is invalid. Check its UTF-8 encoding, JSON, and schema."
        ) from exc
    return parsed.decisions


def save_repo_decision(repo_root: Path, decision: RepoDecision) -> Path:
    """Append a decision revision to ``.secondpass-decisions.json``.

    Decisions are stored append-only so superseding or revoking a decision
    preserves audit history; lookup resolves the latest entry per fingerprint.
    """
    path = decisions_file_path(repo_root)
    existing = load_repo_decisions(repo_root) if path.is_file() else []
    payload = RepoDecisionsFile(decisions=[*existing, decision])
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f"{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temp_file:
            temp_path = Path(temp_file.name)
            temp_file.write(
                json.dumps(payload.model_dump(mode="json"), indent=2) + "\n"
            )
            temp_file.flush()
            os.fsync(temp_file.fileno())

        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return path


def resolve_latest_decisions(decisions: list[RepoDecision]) -> dict[str, RepoDecision]:
    """Return the latest recorded decision per fingerprint."""
    latest: dict[str, RepoDecision] = {}
    for decision in decisions:
        latest[decision.fingerprint] = decision
    return latest


def annotate_findings_with_decisions(
    findings: list[dict[str, Any]],
    decisions: list[RepoDecision],
    *,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Classify static findings against repo decisions without hiding expired exceptions.

    Returns ``(active_findings, suppressed_findings, expired_exceptions)``.
    Expired exceptions remain in ``active_findings`` (tagged with their expired
    decision metadata) and are also listed in ``expired_exceptions`` so teams
    re-review them rather than silently grandfathering stale exemptions.
    """
    latest = resolve_latest_decisions(decisions)
    active: list[dict[str, Any]] = []
    suppressed: list[dict[str, Any]] = []
    expired: list[dict[str, Any]] = []

    for finding in findings:
        fp = compute_finding_fingerprint(
            file_path=str(finding.get("path") or ""),
            rule_id=str(finding.get("rule_id") or ""),
            evidence=str(finding.get("snippet") or finding.get("message") or ""),
        )
        enriched = {**finding, "fingerprint": fp}
        decision = latest.get(fp)
        if decision is None or decision.revoked:
            active.append(enriched)
            continue

        decision_meta = {
            "status": decision.status,
            "reason": decision.reason,
            "expires_at": decision.expires_at.isoformat() if decision.expires_at else None,
        }
        if decision.is_active_suppression(now):
            suppressed.append({**enriched, "decision": decision_meta})
        elif decision.status in SUPPRESSING_STATUSES and decision.is_expired(now):
            expired_item = {
                **enriched,
                "decision": {**decision_meta, "expired": True},
            }
            active.append(expired_item)
            expired.append(expired_item)
        else:
            active.append({**enriched, "decision": decision_meta})

    return active, suppressed, expired
