import json
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app.cli import app
from app.scanner import resolve_semgrep


def examples(tmp_path):
    bad = tmp_path / "missing timeout.py"
    good = tmp_path / "with timeout.py"
    bad.write_text('client.fetch("report")\n', encoding="utf-8")
    good.write_text('client.fetch("report", timeout=15)\n', encoding="utf-8")
    return ["--violation", str(bad), "--allowed", str(good)]


def test_comment_draft_previews_and_installs_a_reusable_rule(tmp_path):
    try:
        resolve_semgrep()
    except FileNotFoundError:
        pytest.skip("Semgrep not installed")
    cli = CliRunner()
    args = ["rule-draft", "Always pass a timeout to client.fetch()", *examples(tmp_path)]
    dest = tmp_path / "local.yml"

    preview = cli.invoke(app, args)
    assert preview.exit_code == 0, preview.output
    assert "missing timeout.py:1" in preview.output
    assert "with timeout.py: no matches" in preview.output
    assert not dest.exists()

    saved = cli.invoke(app, [*args, "--save", str(dest)])
    assert saved.exit_code == 0, saved.output
    check = cli.invoke(
        app,
        [
            "review",
            str(tmp_path / "missing timeout.py"),
            "--mode",
            "static",
            "--json",
            "--rules",
            str(dest),
        ],
    )
    assert check.exit_code == 0, check.output
    assert '"finding_count": 1' in check.output

    # Never replace an existing file even when the examples pass.
    dest.write_text("keep me", encoding="utf-8")
    existing = cli.invoke(app, [*args, "--save", str(dest)])
    assert existing.exit_code != 0
    assert dest.read_text(encoding="utf-8") == "keep me"


def test_unsupported_comment_is_not_silently_reinterpreted(tmp_path):
    dest = tmp_path / "local.yml"
    result = CliRunner().invoke(
        app,
        ["rule-draft", "Make this more reliable", *examples(tmp_path), "--save", str(dest)],
    )
    assert result.exit_code != 0
    assert "Unsupported comment" in result.output
    assert not dest.exists()


def test_wrong_expectations_or_invalid_python_cannot_save(tmp_path):
    from app import rule_draft

    cli = CliRunner()
    args = examples(tmp_path)
    dest = tmp_path / "rule.yml"
    rule = ["rule-draft", "Always pass a timeout to client.fetch()", "--save", str(dest)]

    def incomplete(*_args, **_kwargs):
        raise rule_draft.ScanError("Scanner unavailable")

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(rule_draft, "run_static_scan", incomplete)
        result = cli.invoke(app, [*rule, *args])
        assert result.exit_code == 1
        assert "incomplete" in result.output.lower()

    Path(args[-1]).write_text("if no colon\n", encoding="utf-8")
    result = cli.invoke(app, [*rule, *args])
    assert result.exit_code == 1
    assert "not valid Python" in result.output

    Path(args[-1]).write_text("# empty control\n", encoding="utf-8")
    result = cli.invoke(app, [*rule, *args])
    assert result.exit_code == 1
    assert "must contain Python code" in result.output
    assert not dest.exists()


@pytest.mark.parametrize(
    "comment", ["Do not call print()", "Use logger.info() instead of print()"]
)
def test_banned_or_replaced_call_preserves_expected_scope(tmp_path, comment):
    try:
        resolve_semgrep()
    except FileNotFoundError:
        pytest.skip("Semgrep not installed")
    bad, good = tmp_path / "bad.py", tmp_path / "good.py"
    bad.write_text('print("report")\n', encoding="utf-8")
    good.write_text('logger.info("report")\n', encoding="utf-8")
    cli = CliRunner()
    command = ["rule-draft", comment, "--violation", str(bad), "--allowed"]
    result = cli.invoke(app, [*command, str(good)])
    assert result.exit_code == 0, result.output
    assert "bad.py:1" in result.output
    assert "good.py: no matches" in result.output

    output = tmp_path / "local.yml"
    result = cli.invoke(app, [*command, str(bad), "--save", str(output)])
    assert result.exit_code == 1
    assert "Examples did not behave as expected" in result.output
    assert not output.exists()


def test_unsupported_qualifiers_do_not_create_a_broader_rule(tmp_path):
    result = CliRunner().invoke(
        app,
        ["rule-draft", "Do not call print() in production handlers", *examples(tmp_path)],
    )
    assert result.exit_code == 1
    assert "Unsupported comment" in result.output


def test_allowed_example_cannot_hide_a_match_with_a_suppression(tmp_path):
    try:
        resolve_semgrep()
    except FileNotFoundError:
        pytest.skip("Semgrep not installed")
    args = examples(tmp_path)
    Path(args[-1]).write_text('client.fetch("report")  # nosemgrep\n', encoding="utf-8")
    dest = tmp_path / "rule.yml"
    result = CliRunner().invoke(
        app,
        ["rule-draft", "Always pass a timeout to client.fetch()", *args, "--save", str(dest)],
    )
    assert result.exit_code == 1, result.output
    assert "suppression" in result.output
    assert not dest.exists()


def test_drafted_rule_can_be_rerun_on_changed_lines(tmp_path, monkeypatch):
    try:
        resolve_semgrep()
    except FileNotFoundError:
        pytest.skip("Semgrep not installed")
    if not shutil.which("git"):
        pytest.skip("Git not installed")

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    service = tmp_path / "service.py"
    old_call = 'client.fetch("old")\n'
    service.write_text(old_call + "x = 1\n", encoding="utf-8")
    git("init", "-q")
    git("add", "--", service.name)
    git(
        "-c", "user.name=Test",
        "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false",
        "commit", "-qm", "baseline",
    )

    monkeypatch.chdir(tmp_path)
    cli = CliRunner()
    rule = tmp_path / "project-review.yml"
    saved = cli.invoke(
        app,
        [
            "rule-draft",
            "Always pass a timeout to client.fetch()",
            *examples(tmp_path),
            "--save",
            str(rule),
        ],
    )
    assert saved.exit_code == 0, saved.output

    command = ["review", "--mode", "static", "--diff", "--json", "--rules", str(rule)]
    service.write_text(old_call + 'client.fetch("new")\n', encoding="utf-8")
    changed = cli.invoke(app, command)
    assert changed.exit_code == 0, changed.output
    report = json.loads(changed.stdout)
    assert report["coverage_status"] == "ok"
    assert [(f["path"], f["line"], f["rule_id"]) for f in report["findings"]] == [
        ("service.py", 2, "local.require-timeout.client.fetch")
    ]

    service.write_text(old_call + 'client.fetch("new", timeout=15)\n', encoding="utf-8")
    fixed = cli.invoke(app, command)
    assert fixed.exit_code == 0, fixed.output
    fixed_report = json.loads(fixed.stdout)
    assert fixed_report["coverage_status"] == "ok"
    assert fixed_report["findings"] == []


@pytest.mark.parametrize(
    ("comment", "argument", "value", "callee"),
    [
        ("Never pass shell=True to subprocess.run()", "shell", "True", "subprocess.run"),
        ("Do not set verify=False in requests.get()", "verify", "False", "requests.get"),
        ("Avoid debug=True on app.run()", "debug", "True", "app.run"),
        ("Please never pass timeout = None to client.fetch().", "timeout", "None", "client.fetch"),
        ("Avoid retries=0 on client.fetch()", "retries", "0", "client.fetch"),
        ("Don't set timeout=-1.5 in client.fetch()", "timeout", "-1.5", "client.fetch"),
        ("Never pass mode=DEFAULT to client.fetch()", "mode", "DEFAULT", "client.fetch"),
    ],
)
def test_forbidden_keyword_drafts_exact_rule(comment, argument, value, callee):
    from app.rule_draft import draft_rule

    rule = draft_rule(comment)
    assert rule == {
        "id": f"local.forbid-{argument}-{value}.{callee}",
        "message": f"Do not pass {argument}={value} to {callee}().",
        "pattern": f"{callee}(..., {argument}={value}, ...)",
        "languages": ["python"],
        "severity": "WARNING",
    }


@pytest.mark.parametrize(
    "comment",
    [
        "Never pass shell=True to subprocess.run() in production handlers",
        "Avoid debug=True on app.run() unless testing",
        "Never pass shell=not flag to subprocess.run()",
        "Never pass shell=make_value() to subprocess.run()",
        "Never pass shell='True' to subprocess.run()",
        "Never pass shell=options.enabled to subprocess.run()",
        "Never pass shell=class to subprocess.run()",
        "Never pass class=True to subprocess.run()",
        "Never pass shell=True to class.run()",
        "Never pass shell=True, check=False to subprocess.run()",
        "Never pass timeout=01 to client.fetch()",
    ],
)
def test_forbidden_keyword_rejects_unsupported_values_and_qualifiers(comment):
    from app.rule_draft import draft_rule

    with pytest.raises(ValueError):
        draft_rule(comment)


def test_forbidden_keyword_preview_and_save_only_with_matching_controls(tmp_path):
    try:
        resolve_semgrep()
    except FileNotFoundError:
        pytest.skip("Semgrep not installed")
    cli = CliRunner()
    bad, good = tmp_path / "bad.py", tmp_path / "good.py"
    bad.write_text(
        'subprocess.run(["echo", "test"], check=True, shell=True)\n',
        encoding="utf-8",
    )
    good.write_text(
        'subprocess.run(["echo", "test"], shell=False)\n'
        'subprocess.run(["echo", "test"])\n'
        'other.run(["echo", "test"], shell=True)\n',
        encoding="utf-8",
    )
    command = [
        "rule-draft", "Never pass shell=True to subprocess.run()",
        "--violation", str(bad), "--allowed",
    ]
    dest = tmp_path / "local.yml"

    preview = cli.invoke(app, [*command, str(good)])
    assert preview.exit_code == 0, preview.output
    assert "bad.py:1" in preview.output
    assert "good.py: no matches" in preview.output
    assert not dest.exists()

    rejected = cli.invoke(app, [*command, str(bad), "--save", str(dest)])
    assert rejected.exit_code == 1, rejected.output
    assert "Examples did not behave as expected" in rejected.output
    assert not dest.exists()

    saved = cli.invoke(app, [*command, str(good), "--save", str(dest)])
    assert saved.exit_code == 0, saved.output
    rule = json.loads(dest.read_text(encoding="utf-8"))["rules"][0]
    assert rule["id"] == "local.forbid-shell-True.subprocess.run"
    assert rule["pattern"] == "subprocess.run(..., shell=True, ...)"
