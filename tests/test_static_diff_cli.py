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


@pytest.mark.parametrize("flags", [
    ["--json", "--format", "markdown"],
    ["--format", "markdown", "--json"],
    ["--json", "--format", "text"],
])
def test_static_rejects_conflicting_output_formats(flags):
    result = CliRunner().invoke(
        app, ["review", "--mode", "static", "--diff", *flags]
    )
    assert result.exit_code == 2
    assert "conflicts" in result.stderr
    assert not result.stdout.strip()


@pytest.mark.parametrize("returncode, coverage", [
    (0, "ok"),
    (2, "inconclusive"),
])
def test_static_diff_markdown_output(
    tmp_path, monkeypatch, returncode, coverage
):
    path = _init_repo_with_file(tmp_path, "service.py", "x = 1\n")
    path.write_text("x = 2\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_semgrep(monkeypatch, path, [], returncode=returncode)

    result = CliRunner().invoke(
        app, ["review", "--mode", "static", "--diff",
              "--format", "markdown"]
    )

    assert result.exit_code == (0 if returncode == 0 else 1)
    assert f"**Coverage:** {coverage}" in result.stdout
    assert "**Findings:** 0" in result.stdout
    assert ("Coverage is incomplete" in result.stdout) == (returncode != 0)


def test_static_markdown_formatter_includes_report_details():
    from app.static_report import format_static_markdown

    finding = {
        "path": "service.py",
        "line": 3,
        "severity": "WARNING",
        "rule_id": "local.avoid.print",
        "message": "Avoid print",
        "fingerprint": "sp-example",
        "decision": {
            "expired": True,
            "expires_at": "2026-12-01T00:00:00+00:00",
            "reason": "Migration window",
        },
    }

    report = {
        "coverage_status": "inconclusive",
        "finding_count": 1,
        "findings": [finding],
        "suppressed_count": 2,
        "expired_exceptions": [finding],
        "skipped_files": [
            {"path": "other.py", "reason": "file limit reached"}
        ],
        "untracked_python_omitted": 1,
    }

    output = format_static_markdown(report)

    assert "Coverage is incomplete" in output
    assert "service.py:3" in output
    assert "WARNING" in output
    assert "local.avoid.print" in output
    assert "Avoid print" in output
    assert "sp-example" in output
    assert "Suppressed decisions:** 2" in output
    assert "Expired exceptions requiring re-review" in output
    assert "Migration window" in output
    assert "other.py" in output
    assert "Untracked Python files omitted:** 1" in output


def test_static_diff_output_format_compatibility(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "service.py", "x = 1\n")
    path.write_text("x = 2\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_semgrep(monkeypatch, path, [])

    cli = CliRunner()
    args = ["review", "--mode", "static", "--diff"]

    legacy = cli.invoke(app, args + ["--json"])
    explicit = cli.invoke(app, args + ["--format", "json"])
    combined = cli.invoke(app, args + ["--json", "--format", "json"])

    assert legacy.exit_code == explicit.exit_code == combined.exit_code == 0
    assert json.loads(legacy.stdout) == json.loads(explicit.stdout)
    assert json.loads(legacy.stdout) == json.loads(combined.stdout)

    default = cli.invoke(app, args)
    text = cli.invoke(app, args + ["--format", "text"])

    assert default.exit_code == text.exit_code == 0
    assert default.stdout == text.stdout


def _mock_print_rule(monkeypatch, during_scan=lambda: None) -> list[str]:
    """Report every line with `print(` in the files that the scanner really gets."""
    import app.scanner as scanner

    monkeypatch.setattr("app.scanner.resolve_semgrep", lambda: "semgrep")
    real_run = subprocess.run
    scanned: list[str] = []

    def run(argv, *args, **kwargs):
        if argv[0] != "semgrep":
            return real_run(argv, *args, **kwargs)
        paths = argv[argv.index("--json") + 1 :]
        scanned.extend(paths)
        results = [
            {
                "check_id": "no-print",
                "path": path,
                "start": {"line": number},
                "end": {"line": number},
                "extra": {"message": "Do not call print()."},
            }
            for path in paths
            for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1)
            if "print(" in line
        ]
        during_scan()
        payload = {"paths": {"scanned": paths}, "errors": [], "results": results}
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(scanner.subprocess, "run", run)
    return scanned


def _git_in(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _review_staged(*flags: str):
    return CliRunner().invoke(app, ["review", "--mode", "static", "--diff", "--staged", *flags])


def test_staged_ignores_unstaged_edits_and_keeps_staged_line_numbers(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "service.py", "x = 1\ny = 2\n")
    path.write_text("x = 1\nprint('staged')\ny = 2\n", encoding="utf-8")
    _git_in(tmp_path, "add", "-A")
    unstaged = "# moved\n# down\nprint('unstaged')\nx = 1\ny = 2\n"
    path.write_text(unstaged, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    scanned = _mock_print_rule(monkeypatch)

    result = _review_staged("--json")
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["analysis_scope"] == "staged_index_vs_head_finding_start_lines"
    assert report["coverage_status"] == "ok"
    assert report["selected_files"] == ["service.py"]
    assert [(f["path"], f["line"], f["snippet"]) for f in report["findings"]] == [
        ("service.py", 2, "print('staged')")
    ]
    assert str(Path(scanned[0]).parent) not in result.stdout
    # The scan used a copy, which is gone, and left the working tree alone.
    assert Path(scanned[0]) != path and not Path(scanned[0]).exists()
    assert path.read_text(encoding="utf-8") == unstaged

    working_tree = CliRunner().invoke(app, ["review", "--mode", "static", "--diff", "--json"])
    report = json.loads(working_tree.stdout)
    assert report["analysis_scope"] == "tracked_working_tree_vs_head_finding_start_lines"
    assert [f["line"] for f in report["findings"]] == [3]


def test_staged_rules_can_be_limited_to_folders(tmp_path, monkeypatch):
    """Runs the real scanner: `paths:` must be relative to the repository, not the temporary copy."""
    _init_repo_with_file(tmp_path, "README.md", "hello\n")
    for folder in ("src", "lib"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "run.py").write_text("print('x')\n", encoding="utf-8")
    _git_in(tmp_path, "add", "-A")
    rules = tmp_path / "rules.yml"
    rules.write_text(
        json.dumps(
            {
                "rules": [
                    {
                        "id": "only-src",
                        "languages": ["python"],
                        "severity": "WARNING",
                        "message": "No print in src.",
                        "pattern": "print(...)",
                        "paths": {"include": ["src/*.py"]},
                    },
                    {
                        "id": "everywhere",
                        "languages": ["python"],
                        "severity": "WARNING",
                        "message": "No print.",
                        "pattern": "print(...)",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = _review_staged("--rules", str(rules), "--json")
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["coverage_status"] == "ok"
    assert [(f["path"], f["rule_id"]) for f in report["findings"]] == [
        ("lib/run.py", "everywhere"),
        ("src/run.py", "everywhere"),
        ("src/run.py", "only-src"),
    ]


def test_staged_violation_fails_even_when_the_working_tree_is_fixed(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "app.py", "x = 1\n")
    path.write_text("x = 1\nprint('hi')\n", encoding="utf-8")
    _git_in(tmp_path, "add", "-A")
    path.unlink()
    monkeypatch.chdir(tmp_path)
    _mock_print_rule(monkeypatch)
    failed = _review_staged("--json", "--fail-on-findings")
    assert failed.exit_code == 1, failed.output
    assert json.loads(failed.stdout)["finding_count"] == 1
    text = _review_staged()
    assert text.exit_code == 0, text.output
    assert "staged Python changes against HEAD" in text.stdout
    assert "app.py:2" in text.stdout


def test_unstaged_violation_passes_the_staged_gate(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "app.py", "x = 1\n")
    path.write_text("x = 1\nprint('hi')\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    scanned = _mock_print_rule(monkeypatch)
    result = _review_staged("--json", "--fail-on-findings")
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert (report["coverage_status"], report["findings"]) == ("not_applicable", [])
    assert scanned == []


def test_staged_deletions_and_other_files(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "old.py", "print('old')\n")
    _git_in(tmp_path, "rm", "-q", "--cached", "old.py")
    (tmp_path / "notes.txt").write_text("print('text')\n", encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "new file.py").write_text("print('new')\n", encoding="utf-8")
    _git_in(tmp_path, "add", "--", "notes.txt", "pkg")
    monkeypatch.chdir(tmp_path)
    _mock_print_rule(monkeypatch)
    result = _review_staged("--json")
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert path.exists()
    assert report["coverage_status"] == "ok"
    assert report["skipped_files"] == [{"path": "old.py", "reason": "deleted"}]
    assert report["untracked_python_omitted"] == 1
    assert [(f["path"], f["line"]) for f in report["findings"]] == [("pkg/new file.py", 1)]


def test_staged_reports_what_it_cannot_review(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "app.py", "x = 1\n")
    _git_in(tmp_path, "checkout", "-q", "-b", "other")
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false")
    path.write_text("x = 2\n", encoding="utf-8")
    _git_in(tmp_path, *identity, "commit", "-qam", "two")
    _git_in(tmp_path, "checkout", "-q", "-")
    path.write_text("x = 3\n", encoding="utf-8")
    _git_in(tmp_path, *identity, "commit", "-qam", "three")
    subprocess.run(["git", *identity, "merge", "other"], cwd=tmp_path, capture_output=True)
    (tmp_path / "big.py").write_text("#" * (1024 * 1024 + 1), encoding="utf-8")
    _git_in(tmp_path, "add", "big.py")
    blob = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"], cwd=tmp_path, input=b"app.py", capture_output=True, check=True
    ).stdout.decode().strip()
    _git_in(tmp_path, "update-index", "--add", "--cacheinfo", f"120000,{blob},link.py")
    monkeypatch.chdir(tmp_path)
    _mock_print_rule(monkeypatch)
    result = _review_staged("--json", "--fail-on-findings")
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["skipped_files"] == [
        {"path": "app.py", "reason": "unresolved merge conflict"},
        {"path": "big.py", "reason": "not a regular file under 1 MiB"},
        {"path": "link.py", "reason": "not a regular in-repo path"},
    ]


def test_staged_change_during_the_scan_is_inconclusive(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "app.py", "x = 1\n")
    path.write_text("x = 1\nprint('hi')\n", encoding="utf-8")
    _git_in(tmp_path, "add", "-A")
    path.write_text("x = 1\ny = 2\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_print_rule(monkeypatch, during_scan=lambda: _git_in(tmp_path, "add", "-A"))
    report = json.loads(_review_staged("--json").stdout)
    assert report["coverage_status"] == "inconclusive"
    assert report["findings"] == []
    assert report["skipped_files"] == [{"path": "app.py", "reason": "file changed during review; rerun"}]


def test_staged_uses_the_staged_decisions(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "app.py", "x = 1\n")
    path.write_text("x = 1\nprint('hi')\n", encoding="utf-8")
    _git_in(tmp_path, "add", "-A")
    fingerprint = compute_finding_fingerprint(file_path="app.py", rule_id="no-print", evidence="print('hi')")
    save_repo_decision(
        tmp_path,
        RepoDecision(
            fingerprint=fingerprint,
            rule_id="no-print",
            file_path="app.py",
            status="false_positive",
            reason="Command line output.",
        ),
    )
    monkeypatch.chdir(tmp_path)
    _mock_print_rule(monkeypatch)
    assert json.loads(_review_staged("--json").stdout)["finding_count"] == 1
    _git_in(tmp_path, "add", "-A")
    report = json.loads(_review_staged("--json").stdout)
    assert (report["finding_count"], report["suppressed_count"]) == (0, 1)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--staged"], "--staged requires --mode static --diff."),
        (["--staged", "--diff"], "--staged requires --mode static --diff."),
        (["--staged", "--mode", "static"], "--staged requires --mode static --diff."),
        (["--staged", "--mode", "static", "--diff", "--base", "HEAD~1"], "--staged compares with HEAD"),
    ],
)
def test_staged_rejects_other_flag_combinations(arguments, message):
    result = CliRunner().invoke(app, ["review", *arguments])
    assert result.exit_code == 2
    assert message in result.stderr


def test_staged_works_with_a_scanner_that_has_no_project_root(tmp_path, monkeypatch):
    path = _init_repo_with_file(tmp_path, "service.py", "x = 1\n")
    path.write_text("x = 1\nprint('staged')\n", encoding="utf-8")
    _git_in(tmp_path, "add", "-A")
    monkeypatch.chdir(tmp_path)
    _mock_print_rule(monkeypatch)
    import app.scanner as scanner

    newer, calls = scanner.subprocess.run, []

    def older(argv, *args, **kwargs):
        if argv[0] == "semgrep":
            calls.append("--project-root" in argv)
            if calls[-1]:
                message = "Usage: semgrep scan [OPTIONS] [TARGETS]...\n\nError: No such option: --project-root\n"
                return SimpleNamespace(returncode=2, stdout="", stderr=message)
        return newer(argv, *args, **kwargs)

    monkeypatch.setattr(scanner.subprocess, "run", older)
    result = _review_staged("--json")
    assert result.exit_code == 0, result.output
    assert [f["line"] for f in json.loads(result.stdout)["findings"]] == [2]
    assert calls == [True, False]
