import subprocess
from pathlib import Path

import pytest

import app.gitdiff as gitdiff


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture(autouse=True)
def isolated_git_config(monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "missing.gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    source = tmp_path / "service.py"
    source.write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "--", "service.py")
    _git(tmp_path, "commit", "-qm", "baseline")
    return tmp_path


def test_staged_diff_ignores_mnemonic_prefix(repo):
    _git(repo, "config", "diff.mnemonicPrefix", "true")
    (repo / "service.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    _git(repo, "add", "--", "service.py")

    selection = gitdiff.collect_diff_selection(repo)

    assert selection.mode == "staged"
    assert [changed.path.name for changed in selection.files] == ["service.py"]
    assert selection.files[0].ranges == [(2, 2)]


def test_unstaged_diff_ignores_mnemonic_prefix(repo):
    _git(repo, "config", "diff.mnemonicPrefix", "true")
    (repo / "service.py").write_text("x = 1\ny = 2\n", encoding="utf-8")

    selection = gitdiff.collect_diff_selection(repo)

    assert selection.mode == "unstaged"
    assert [changed.path.name for changed in selection.files] == ["service.py"]
    assert selection.files[0].ranges == [(2, 2)]


def test_clean_tree_has_no_changed_files(repo):
    _git(repo, "config", "diff.mnemonicPrefix", "true")

    selection = gitdiff.collect_diff_selection(repo)

    assert selection.files == []


def test_diff_arguments_disable_user_diff_settings(monkeypatch, tmp_path):
    calls = []

    def fake_run_git(args, *, cwd):
        calls.append(list(args))
        if args[:2] == ["rev-parse", "--show-toplevel"]:
            return subprocess.CompletedProcess(["git", *args], 0, str(tmp_path) + "\n", "")
        return subprocess.CompletedProcess(["git", *args], 0, "", "")

    monkeypatch.setattr(gitdiff, "_run_git", fake_run_git)

    selection = gitdiff.collect_diff_selection(tmp_path)

    assert selection.files == []
    diff_calls = [args for args in calls if "diff" in args]
    assert len(diff_calls) == 2
    for args in diff_calls:
        assert "--no-ext-diff" in args
        assert "--no-textconv" in args
        assert "--no-renames" in args
        mp_idx = args.index("diff.mnemonicPrefix=false")
        assert mp_idx > 0 and args[mp_idx - 1] == "-c"
        assert mp_idx < args.index("diff")
