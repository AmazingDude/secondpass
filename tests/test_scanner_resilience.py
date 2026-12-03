"""Semgrep executable discovery and failure handling without a live scan."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.scanner import ScanError, format_semgrep_failure_message, run_static_scan


def test_static_scan_finds_semgrep_beside_symlinked_venv_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_python = tmp_path / "base" / "python"
    base_python.parent.mkdir()
    base_python.touch()
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    venv_python = venv_bin / "python"
    try:
        venv_python.symlink_to(base_python)
    except OSError as exc:
        # Windows may deny symlink creation to the test process.
        if getattr(exc, "winerror", None) not in {5, 1314}:
            raise
        venv_python.touch()
        resolve = Path.resolve

        def resolve_link(path, *args, **kwargs):
            return base_python if path == venv_python else resolve(path, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", resolve_link)
    semgrep = venv_bin / "semgrep"
    semgrep.touch()
    monkeypatch.setattr(sys, "executable", str(venv_python))
    monkeypatch.setenv("PATH", str(base_python.parent))

    def scan(command, **kwargs):
        assert command[0] == str(semgrep)
        return SimpleNamespace(returncode=0, stdout='{"results": []}', stderr="")

    monkeypatch.setattr("app.scanner.subprocess.run", scan)
    assert run_static_scan(["sample.py"]) == []


def test_format_network_dns_failure_is_short_clean_message() -> None:
    noisy = """
Traceback (most recent call last):
  File ".../semgrep/commands/scan.py", line 1, in <module>
    ...
requests.exceptions.ConnectionError: HTTPSConnectionPool(host='semgrep.dev', port=443):
Max retries exceeded with url: /c/p/python
(Caused by NewConnectionError('<urllib3.connection.HTTPSConnection object>:
Failed to establish a new connection: [Errno 11001] getaddrinfo failed'))
"""
    message = format_semgrep_failure_message(stderr=noisy)
    assert message == (
        "Semgrep scan failed: network error, falling back to logic-review"
    )
    assert "Traceback" not in message
    assert "getaddrinfo" not in message


def test_run_static_scan_network_failure_raises_clean_scan_error(monkeypatch) -> None:
    noisy_stderr = (
        "HTTPSConnectionPool(host='semgrep.dev', port=443): "
        "Max retries exceeded (Caused by getaddrinfo failed)"
    )

    monkeypatch.setattr(
        "app.scanner._resolve_semgrep",
        lambda: "semgrep",
    )
    monkeypatch.setattr(
        "app.scanner.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=2,
            stderr=noisy_stderr,
            stdout="",
        ),
    )

    with pytest.raises(ScanError) as exc_info:
        run_static_scan(["some/file.py"])

    assert str(exc_info.value) == (
        "Semgrep scan failed: network error, falling back to logic-review"
    )
    assert "Traceback" not in str(exc_info.value)
