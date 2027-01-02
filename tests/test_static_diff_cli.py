import json
import pytest
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from app.cli import app
from app.decisions import RepoDecision, compute_finding_fingerprint, save_repo_decision
from app.mcp_server import review_code_tool


def _init_repo_with_file(tmp_path: Path, filename: str, content: str) -> Path:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    path = tmp_path / filename
    path.write_text(content, encoding="utf-8")
    git("add", "--", filename)
    git(
        "-c", "user.name=Test",
        "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false",
        "commit", "-qm", "baseline",
    )
    return path


def _mock_semgrep(monkeypatch, path: Path, results: list[dict], *, returncode: int = 0) -> None:
    monkeypatch.setattr("app.scanner.resolve_semgrep", lambda: "semgrep")
    import app.scanner as scanner

    real_run = subprocess.run

    def run(argv, *args, **kwargs):
        if argv[0] != "semgrep":
            return real_run(argv, *args, **kwargs)
        payload = {
            "paths": {"scanned": [str(path)] if returncode == 0 else []},
            "errors": [] if returncode == 0 else [{"message": "scan error"}],
            "results": results,
        }
        return SimpleNamespace(returncode=returncode, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(scanner.subprocess, "run", run)


def test_static_diff_reports_only_matches_on_changed_lines(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "service code.py", "import tkinter\n\nx = 1\n")
    path.write_text("import tkinter\n\nprint('label')\n", encoding="utf-8")
    (tmp_path / "scratch.py").write_text("print('draft')\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_semgrep(
        monkeypatch,
        path,
        [
            {
                "check_id": rule,
                "path": str(path),
                "start": {"line": line},
                "end": {"line": line},
                "extra": {"message": rule},
            }
            for line, rule in ((1, "old"), (3, "new"))
        ],
    )
    result = CliRunner().invoke(app, ["review", "--mode", "static", "--diff", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["coverage_status"] == "ok"
    assert report["untracked_python_omitted"] == 1
    assert [(f["path"], f["line"], f["rule_id"]) for f in report["findings"]] == [
        (path.name, 3, "new")
    ]


def test_static_diff_fail_on_findings_exit_codes(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "app.py", "x = 1\n")
    path.write_text("x = 1\nprint('hi')\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_semgrep(
        monkeypatch,
        path,
        [
            {
                "check_id": "local.avoid.print",
                "path": str(path),
                "start": {"line": 2},
                "end": {"line": 2},
                "extra": {"message": "Do not call print()."},
            }
        ],
    )
    cli = CliRunner()
    # Findings exist -> exit 1 with --fail-on-findings
    failed = cli.invoke(
        app, ["review", "--mode", "static", "--diff", "--json", "--fail-on-findings"]
    )
    assert failed.exit_code == 1, failed.output
    assert json.loads(failed.stdout)["finding_count"] == 1

    # Incomplete scan -> exit 2 with --fail-on-findings
    _mock_semgrep(monkeypatch, path, [], returncode=2)
    incomplete = cli.invoke(
        app, ["review", "--mode", "static", "--diff", "--json", "--fail-on-findings"]
    )
    assert incomplete.exit_code == 2, incomplete.output

    # Clean scan -> exit 0 with --fail-on-findings
    _mock_semgrep(monkeypatch, path, [], returncode=0)
    clean = cli.invoke(
        app, ["review", "--mode", "static", "--diff", "--json", "--fail-on-findings"]
    )
    assert clean.exit_code == 0, clean.output


def test_static_diff_rejects_invalid_base_ref(tmp_path, monkeypatch):
    _init_repo_with_file(tmp_path, "app.py", "x = 1\n")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(
        app, ["review", "--mode", "static", "--diff", "--base", "--bad-flag"]
    )
    assert result.exit_code == 1


def test_static_diff_with_no_tracked_changes_is_not_a_clean_review(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-c", "user.name=Test",
            "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false",
            "commit", "--allow-empty", "-qm", "baseline",
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    (tmp_path / "not staged.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["review", "--mode", "static", "--diff", "--json"])
    assert result.exit_code == 0
    report = json.loads(result.stdout)
    assert report["coverage_status"] == "not_applicable"
    assert report["untracked_python_omitted"] == 1
    assert report["selected_files"] == []


def test_static_diff_applies_repo_decisions_and_surfaces_expired_exceptions(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "service.py", "x = 1\n")
    path.write_text("x = 1\nprint('suppressed')\nprint('expired')\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    fp_suppressed = compute_finding_fingerprint(
        file_path="service.py",
        rule_id="local.avoid.print",
        evidence="print('suppressed')",
    )
    fp_expired = compute_finding_fingerprint(
        file_path="service.py",
        rule_id="local.avoid.print",
        evidence="print('expired')",
    )
    save_repo_decision(
        tmp_path,
        RepoDecision(
            fingerprint=fp_suppressed,
            rule_id="local.avoid.print",
            file_path="service.py",
            status="false_positive",
            reason="CLI progress output intended here",
        ),
    )
    save_repo_decision(
        tmp_path,
        RepoDecision(
            fingerprint=fp_expired,
            rule_id="local.avoid.print",
            file_path="service.py",
            status="temporary_exception",
            reason="Migration window",
            expires_at=datetime.now(timezone.utc) - timedelta(days=1),
        ),
    )

    _mock_semgrep(
        monkeypatch,
        path,
        [
            {
                "check_id": "local.avoid.print",
                "path": str(path),
                "start": {"line": 2},
                "end": {"line": 2},
                "extra": {"message": "Do not call print()."},
            },
            {
                "check_id": "local.avoid.print",
                "path": str(path),
                "start": {"line": 3},
                "end": {"line": 3},
                "extra": {"message": "Do not call print()."},
            },
        ],
    )
    result = CliRunner().invoke(app, ["review", "--mode", "static", "--diff", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["finding_count"] == 1
    assert report["findings"][0]["line"] == 3
    assert report["findings"][0]["decision"]["expired"] is True
    assert report["suppressed_count"] == 1
    assert report["suppressed_findings"][0]["line"] == 2
    assert len(report["expired_exceptions"]) == 1


def test_mcp_static_diff_reviews_changed_lines_without_keys(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "worker.py", "a = 1\n")
    path.write_text("a = 1\nprint('debug')\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_semgrep(
        monkeypatch,
        path,
        [
            {
                "check_id": "local.avoid.print",
                "path": str(path),
                "start": {"line": 2},
                "end": {"line": 2},
                "extra": {"message": "Do not call print()."},
            }
        ],
    )
    report = json.loads(review_code_tool(mode="static", diff=True))
    assert report["mode"] == "static"
    assert report["coverage_status"] == "ok"
    assert report["finding_count"] == 1
    assert report["findings"][0]["path"] == "worker.py"
    assert report["persisted"] is False


def test_mcp_review_code_docstring_describes_static_diff_support():
    doc = review_code_tool.__doc__ or ""
    assert "rejects diff" not in doc.lower()
    assert "diff=true" in doc.lower()
    assert "tracked working-tree" in doc.lower()


def test_mcp_static_diff_failure_reports_diff_scope(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    report = json.loads(review_code_tool(mode="static", diff=True))
    assert report["mode"] == "static"
    assert report["inconclusive"] is True
    assert report["coverage_status"] == "inconclusive"
    assert report["analysis_scope"] == "tracked_working_tree_vs_head_finding_start_lines"
    assert report["persisted"] is False
    assert "git repository" in report["error"].lower()
    assert "python file" not in report["error"].lower()


def test_mcp_static_file_failure_keeps_single_file_scope(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    report = json.loads(review_code_tool(mode="static", path="missing.py"))
    assert report["inconclusive"] is True
    assert report["coverage_status"] == "inconclusive"
    assert report["analysis_scope"] == "single_python_file_static_patterns"
    assert "Python file" in report["error"]


@pytest.mark.parametrize(
    "payload",
    [b"{invalid", b'{"decisions": "invalid"}', b"\xff"],
)
@pytest.mark.parametrize("fail_on_findings", [False, True])
def test_static_diff_rejects_invalid_decisions(
    tmp_path, monkeypatch, payload, fail_on_findings
):
    path = _init_repo_with_file(tmp_path, "service.py", "x = 1\n")
    path.write_text("x = 2\n", encoding="utf-8")
    (tmp_path / ".secondpass-decisions.json").write_bytes(payload)

    monkeypatch.chdir(tmp_path)
    _mock_semgrep(monkeypatch, path, [])

    args = ["review", "--mode", "static", "--diff", "--json"]
    if fail_on_findings:
        args.append("--fail-on-findings")

    result = CliRunner().invoke(app, args)

    assert result.exit_code == (2 if fail_on_findings else 1)
    assert ".secondpass-decisions.json" in result.stderr
    assert "invalid" in result.stderr.lower()
    assert not result.stdout.strip()
