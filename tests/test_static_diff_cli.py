import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner
from app.cli import app


def test_static_diff_reports_only_matches_on_changed_lines(tmp_path, monkeypatch):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    path = tmp_path / "service code.py"
    path.write_text("import tkinter\n\nx = 1\n", encoding="utf-8")
    git("add", "--", path.name)
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c",
        "commit.gpgsign=false", "commit", "-qm", "baseline")
    path.write_text("import tkinter\n\nprint('label')\n", encoding="utf-8")
    (tmp_path / "scratch.py").write_text("print('draft')\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("app.scanner.resolve_semgrep", lambda: "semgrep")
    import app.scanner as scanner
    real_run = subprocess.run

    def run(argv, *args, **kwargs):
        if argv[0] != "semgrep":
            return real_run(argv, *args, **kwargs)
        assert Path(argv[-1]) == path
        payload = {"paths": {"scanned": [str(path)]}, "errors": [], "results": [
            {"check_id": rule, "path": str(path), "start": {"line": line},
             "end": {"line": line}, "extra": {"message": rule}}
            for line, rule in ((1, "old"), (3, "new"))
        ]}
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(scanner.subprocess, "run", run)
    result = CliRunner().invoke(app, ["review", "--mode", "static", "--diff", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["coverage_status"] == "ok"
    assert report["untracked_python_omitted"] == 1
    assert [(f["path"], f["line"], f["rule_id"]) for f in report["findings"]] == [(path.name, 3, "new")]



def test_static_diff_with_no_tracked_changes_is_not_a_clean_review(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "baseline"],
                   cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "not staged.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["review", "--mode", "static", "--diff", "--json"])
    assert result.exit_code == 0
    report = json.loads(result.stdout)
    assert report["coverage_status"] == "not_applicable"
    assert report["untracked_python_omitted"] == 1
    assert report["selected_files"] == []
