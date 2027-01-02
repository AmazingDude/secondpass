"""Tests for bounded directory scanning in keyless static mode."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from app.cli import app as cli_app
from app.decisions import RepoDecision, compute_finding_fingerprint, save_repo_decision
from app.scanner import Finding, ScanError
from app.static_review import review_static_directory

runner = CliRunner()


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_review_static_directory_clean_directory(tmp_path: Path) -> None:
    _write(tmp_path / "alpha.py", "def add(a: int, b: int) -> int:\n    return a + b\n")
    _write(tmp_path / "sub" / "beta.py", "def mul(a: int, b: int) -> int:\n    return a * b\n")

    report = review_static_directory(tmp_path, max_files=10)

    assert report["mode"] == "static"
    assert report["analysis_scope"] == "bounded_directory_static_patterns"
    assert report["coverage_status"] == "ok"
    assert report["inconclusive"] is False
    assert report["finding_count"] == 0
    assert report["findings"] == []
    assert report["selected_count"] == 2
    assert report["eligible_count"] == 2
    assert report["capped"] is False
    assert report["omitted_by_cap"] == 0
    assert report["selected_files"] == ["alpha.py", "sub/beta.py"]
    assert report["persisted"] is False


def test_review_static_directory_findings_across_multiple_files(tmp_path: Path) -> None:
    _write(
        tmp_path / "a_runner.py",
        "import subprocess\n\ndef run_cmd(cmd: str) -> None:\n    subprocess.run(cmd, shell=True)\n",
    )
    _write(
        tmp_path / "nested" / "b_runner.py",
        "import subprocess\n\ndef run_other(cmd: str) -> None:\n    subprocess.run(cmd, shell=True)\n",
    )
    _write(tmp_path / "clean.py", "def safe() -> int:\n    return 42\n")

    report = review_static_directory(tmp_path, max_files=10)

    assert report["coverage_status"] == "ok"
    assert report["inconclusive"] is False
    assert report["finding_count"] == 2
    assert [f["path"] for f in report["findings"]] == ["a_runner.py", "nested/b_runner.py"]
    assert report["persisted"] is False


def test_review_static_directory_enforces_max_files_and_reports_omitted(tmp_path: Path) -> None:
    for idx in range(5):
        _write(tmp_path / f"mod_{idx}.py", f"def fn_{idx}() -> int:\n    return {idx}\n")

    captured_targets: list[list[str]] = []

    def fake_scan(paths: list[str], *, config_path: Path) -> list[Finding]:
        captured_targets.append(list(paths))
        return []

    with patch("app.static_review.run_static_scan", side_effect=fake_scan):
        report = review_static_directory(tmp_path, max_files=2)

    assert len(captured_targets) == 1
    assert len(captured_targets[0]) == 2
    assert report["max_files"] == 2
    assert report["discovered_count"] == 5
    assert report["eligible_count"] == 5
    assert report["selected_count"] == 2
    assert report["selected_files"] == ["mod_0.py", "mod_1.py"]
    assert report["capped"] is True
    assert report["omitted_by_cap"] == 3
    assert report["skipped_counts"]["omitted_by_cap"] == 3
    assert report["coverage_status"] == "ok"


def test_review_static_directory_include_exclude_and_init_filters(tmp_path: Path) -> None:
    _write(tmp_path / "pkg" / "__init__.py", "VALUE = 1\n")
    _write(tmp_path / "pkg" / "service.py", "def run() -> int:\n    return 1\n")
    _write(tmp_path / "pkg" / "helper.py", "def help_fn() -> int:\n    return 2\n")
    _write(tmp_path / "tests" / "test_service.py", "def test_it() -> None:\n    assert True\n")
    _write(tmp_path / "pkg" / "empty.py", "# only a comment\n")

    with patch("app.static_review.run_static_scan", return_value=[]):
        report = review_static_directory(
            tmp_path,
            max_files=10,
            include=["pkg/*.py"],
            exclude=["**/helper.py"],
            include_init=False,
        )

    assert report["selected_files"] == ["pkg/service.py"]
    assert report["skipped_counts"]["include"] == 1
    assert report["skipped_counts"]["exclude"] == 1
    assert report["skipped_counts"]["init"] == 1
    assert report["skipped_counts"]["trivial"] == 1

    with patch("app.static_review.run_static_scan", return_value=[]):
        report_with_init = review_static_directory(
            tmp_path,
            max_files=10,
            include=["pkg/*.py"],
            exclude=["**/helper.py"],
            include_init=True,
        )

    assert report_with_init["selected_files"] == ["pkg/__init__.py", "pkg/service.py"]
    assert report_with_init["skipped_counts"]["init"] == 0


def test_review_static_directory_incomplete_scan_retains_valid_matches(tmp_path: Path) -> None:
    target = _write(
        tmp_path / "app_mod.py",
        "import subprocess\n\ndef run(cmd: str) -> None:\n    subprocess.run(cmd, shell=True)\n",
    )
    partial: list[Finding] = [
        {
            "rule_id": "secondpass.python.subprocess-shell",
            "severity": "WARNING",
            "path": str(target.resolve()),
            "line": 4,
            "message": "Avoid shell=True",
            "snippet": "subprocess.run(cmd, shell=True)",
        }
    ]

    with patch(
        "app.static_review.run_static_scan",
        side_effect=ScanError("partial failure", findings=partial),
    ):
        report = review_static_directory(tmp_path, max_files=10)

    assert report["coverage_status"] == "inconclusive"
    assert report["inconclusive"] is True
    assert report["finding_count"] == 1
    assert report["findings"][0]["path"] == "app_mod.py"
    assert report["findings"][0]["rule_id"] == "secondpass.python.subprocess-shell"


def test_review_static_directory_empty_is_not_applicable(tmp_path: Path) -> None:
    _write(tmp_path / "empty.py", '"""Only a docstring."""\n')

    report = review_static_directory(tmp_path, max_files=10)

    assert report["coverage_status"] == "not_applicable"
    assert report["inconclusive"] is False
    assert report["selected_count"] == 0
    assert report["finding_count"] == 0


def test_review_static_directory_applies_repo_decisions(tmp_path: Path) -> None:
    target = _write(
        tmp_path / "runner.py",
        "import subprocess\n\ndef run(cmd: str) -> None:\n    subprocess.run(cmd, shell=True)\n",
    )
    snippet = "subprocess.run(cmd, shell=True)"
    rule_id = "secondpass.python.subprocess-shell"
    fp = compute_finding_fingerprint(file_path="runner.py", rule_id=rule_id, evidence=snippet)
    save_repo_decision(
        tmp_path,
        RepoDecision(
            fingerprint=fp,
            rule_id=rule_id,
            file_path="runner.py",
            status="false_positive",
            reason="Controlled internal command",
        ),
    )

    fake_finding: Finding = {
        "rule_id": rule_id,
        "severity": "WARNING",
        "path": str(target.resolve()),
        "line": 4,
        "message": "Avoid shell=True",
        "snippet": snippet,
    }
    with patch("app.static_review.run_static_scan", return_value=[fake_finding]):
        report = review_static_directory(tmp_path, max_files=10)

    assert report["coverage_status"] == "ok"
    assert report["finding_count"] == 0
    assert report["suppressed_count"] == 1
    assert len(report["suppressed_findings"]) == 1


def test_cli_static_directory_json_markdown_and_fail_on_findings(tmp_path: Path) -> None:
    _write(
        tmp_path / "a.py",
        "import subprocess\n\ndef run(cmd: str) -> None:\n    subprocess.run(cmd, shell=True)\n",
    )
    _write(tmp_path / "b.py", "def ok() -> int:\n    return 1\n")
    _write(tmp_path / "c.py", "def ok2() -> int:\n    return 2\n")

    json_res = runner.invoke(
        cli_app,
        ["review", str(tmp_path), "--mode", "static", "--max-files", "2", "--json", "--fail-on-findings"],
    )
    assert json_res.exit_code == 1, json_res.output
    payload = json.loads(json_res.stdout)
    assert payload["coverage_status"] == "ok"
    assert payload["selected_count"] == 2
    assert payload["omitted_by_cap"] == 1
    assert payload["finding_count"] == 1
    assert payload["findings"][0]["path"] == "a.py"
    assert payload["persisted"] is False

    md_res = runner.invoke(
        cli_app,
        ["review", str(tmp_path), "--mode", "static", "--max-files", "2", "--format", "markdown"],
    )
    assert md_res.exit_code == 0, md_res.output
    assert "Eligible Python files omitted by --max-files cap:** 1" in md_res.stdout

    text_res = runner.invoke(
        cli_app,
        ["review", str(tmp_path), "--mode", "static", "--max-files", "2"],
    )
    assert text_res.exit_code == 0, text_res.output
    assert "Omitted by --max-files cap: 1 eligible Python file(s)" in text_res.stdout
    assert "Files scanned: 2 of 3 eligible" in text_res.stdout


def test_cli_static_directory_keyless_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path / "clean.py", "def ok() -> int:\n    return 1\n")
    _write(tmp_path / ".env", "OPENAI_API_KEY=should-never-be-read\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    res = runner.invoke(
        cli_app,
        ["review", str(tmp_path), "--mode", "static", "--json", "--fail-on-findings"],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["coverage_status"] == "ok"
    assert payload["finding_count"] == 0
    assert payload["persisted"] is False
    assert not (tmp_path / ".secondpass").exists()
    assert not (tmp_path / ".chromadb").exists()
    assert "chromadb" not in sys.modules
