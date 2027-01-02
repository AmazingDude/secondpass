"""Checks for the reusable composite GitHub Action (action.yml) and its runner script."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / "action.yml"
SCRIPT = ROOT / "scripts" / "github_action_review.sh"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None or shutil.which("git") is None,
    reason="the composite action runner is a bash script",
)


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_action_metadata_declares_documented_inputs_and_outputs():
    action = _load(ACTION)
    assert action["runs"]["using"] == "composite"
    inputs = action["inputs"]
    assert set(inputs) == {"rules-path", "base-ref", "fail-on-findings", "python-version"}
    assert inputs["rules-path"]["default"] == ""
    assert inputs["base-ref"]["default"] == ""
    assert str(inputs["fail-on-findings"]["default"]).lower() == "true"
    assert str(inputs["python-version"]["default"]) == "3.12"
    assert set(action["outputs"]) == {"exit-code", "result", "coverage-status", "base-ref"}
    for step in action["runs"]["steps"]:
        assert step.get("shell", "bash") == "bash" or "uses" in step


def test_action_pins_third_party_actions_to_ci_shas():
    action = _load(ACTION)
    ci_uses = {
        step["uses"]
        for job in _load(CI_WORKFLOW)["jobs"].values()
        for step in job["steps"]
        if "uses" in step
    }
    used = [step["uses"] for step in action["runs"]["steps"] if "uses" in step]
    assert used, "expected setup-python to be used"
    for ref in used:
        sha = ref.split("@", 1)[1].split()[0]
        assert len(sha) == 40 and all(c in "0123456789abcdef" for c in sha), ref
        assert ref in ci_uses, f"{ref} is not pinned like ci.yml"


def test_action_passes_inputs_through_environment_not_shell_interpolation():
    action = _load(ACTION)
    review = [s for s in action["runs"]["steps"] if s.get("id") == "review"][0]
    assert "${{" not in review["run"]
    assert set(review["env"]) >= {"INPUT_RULES_PATH", "INPUT_BASE_REF", "INPUT_FAIL_ON_FINDINGS"}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-qm", "baseline")
    return repo


def _run(repo: Path, tmp_path: Path, **env_overrides: str) -> tuple[subprocess.CompletedProcess, dict]:
    out = tmp_path / "gh_output.txt"
    out.write_text("", encoding="utf-8")
    env = os.environ.copy()
    env["PATH"] = str(ROOT / ".venv" / "bin") + os.pathsep + env["PATH"] if (ROOT / ".venv" / "bin").exists() else env["PATH"]
    env["GITHUB_OUTPUT"] = str(out)
    for key in ("INPUT_RULES_PATH", "INPUT_BASE_REF", "INPUT_FAIL_ON_FINDINGS", "PR_BASE_REF"):
        env.pop(key, None)
    env.update(env_overrides)
    proc = subprocess.run(["bash", str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True, timeout=180)
    outputs = dict(
        line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines() if "=" in line
    )
    return proc, outputs


needs_cli = pytest.mark.skipif(
    shutil.which("secondpass") is None and not (ROOT / ".venv" / "bin" / "secondpass").exists(),
    reason="secondpass CLI is not installed",
)


@needs_cli
def test_clean_change_exits_zero(tmp_path):
    repo = _repo(tmp_path)
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    proc, outputs = _run(repo, tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert outputs["exit-code"] == "0"
    assert outputs["result"] == "clean"
    assert outputs["base-ref"] == "HEAD"


@needs_cli
def test_findings_exit_one_is_reported_as_findings(tmp_path):
    repo = _repo(tmp_path)
    (repo / "app.py").write_text("import subprocess\nsubprocess.run('ls', shell=True)\n", encoding="utf-8")
    proc, outputs = _run(repo, tmp_path)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert outputs["result"] == "findings"
    assert "exit code 1" in proc.stdout


@needs_cli
def test_findings_do_not_fail_when_gate_disabled(tmp_path):
    repo = _repo(tmp_path)
    (repo / "app.py").write_text("import subprocess\nsubprocess.run('ls', shell=True)\n", encoding="utf-8")
    proc, outputs = _run(repo, tmp_path, INPUT_FAIL_ON_FINDINGS="false")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert outputs["result"] == "findings"


@needs_cli
def test_missing_base_ref_is_an_error_not_clean(tmp_path):
    repo = _repo(tmp_path)
    proc, outputs = _run(repo, tmp_path, INPUT_BASE_REF="does-not-exist")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert outputs["result"] == "error"
    assert outputs["coverage-status"] == "unknown"


@needs_cli
def test_oversized_changed_file_is_inconclusive_exit_two(tmp_path):
    repo = _repo(tmp_path)
    (repo / "app.py").write_text("x = 1\n" + "# pad\n" * 200000, encoding="utf-8")
    assert (repo / "app.py").stat().st_size > 1024 * 1024
    proc, outputs = _run(repo, tmp_path)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert outputs["result"] == "inconclusive"
    assert outputs["coverage-status"] == "inconclusive"
    assert "must not be treated as clean" in proc.stdout


@needs_cli
def test_pr_base_branch_resolves_to_origin_ref(tmp_path):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", base)
    _git(repo, "checkout", "-qb", "feature")
    (repo / "app.py").write_text("import subprocess\nsubprocess.run('ls', shell=True)\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "feature")
    proc, outputs = _run(repo, tmp_path, PR_BASE_REF="main")
    assert outputs["base-ref"] == "origin/main"
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert outputs["result"] == "findings"


@needs_cli
def test_explicit_branch_name_falls_back_to_origin(tmp_path):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/release", base)
    (repo / "app.py").write_text("x = 3\n", encoding="utf-8")
    proc, outputs = _run(repo, tmp_path, INPUT_BASE_REF="release")
    assert outputs["base-ref"] == "origin/release"
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_invalid_fail_on_findings_value_fails(tmp_path):
    repo = _repo(tmp_path)
    proc, _ = _run(repo, tmp_path, INPUT_FAIL_ON_FINDINGS="maybe")
    assert proc.returncode == 2
    assert "fail-on-findings must be true or false" in proc.stdout + proc.stderr
