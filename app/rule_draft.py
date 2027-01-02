"""Draft and preview a small set of local Python call rules from review comments."""

from __future__ import annotations

import ast
import io
import json
import keyword
import re
import tokenize
from pathlib import Path
from tempfile import TemporaryDirectory

from app.scanner import ScanError, run_static_scan

_NAME = r"[A-Za-z_][A-Za-z_0-9]*"
_CALL = rf"({_NAME}(?:\.{_NAME})*)\(\)"
_NUMBER = r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?"
_LIMIT = 64 * 1024


def draft_rule(comment: str) -> dict:
    """Translate recognized comments only; never guess what a qualifier means."""
    if len(comment) > 500 or len(comment.splitlines()) != 1:
        raise ValueError("Use one short review comment.")
    sentence = " ".join(comment.replace("’", "'").replace(chr(96), "").split())
    required = re.fullmatch(
        rf"(?:please )?(?:always )?(?:pass|add|set) (?:an? )?({_NAME})"
        rf"(?:=| keyword(?: argument)?)? (?:to|on|in) {_CALL}\.?",
        sentence,
        re.IGNORECASE,
    )
    forbidden_keyword = re.fullmatch(
        rf"(?:please )?(?:don't|do not|never|avoid) (?:pass |set |use |using |passing |setting )?"
        rf"({_NAME})\s*=\s*({_NAME}|{_NUMBER}) (?:to|on|in) {_CALL}\.?",
        sentence,
        re.IGNORECASE | re.ASCII,
    )
    banned = re.fullmatch(
        rf"(?:please )?(?:don't|do not|never|avoid) (?:use |using |call |calling )?{_CALL}\.?",
        sentence,
        re.IGNORECASE,
    )
    replacement = re.fullmatch(
        rf"(?:please )?use {_CALL} instead of {_CALL}\.?",
        sentence,
        re.IGNORECASE,
    )
    if required:
        argument, callee = required.groups()
        names = [argument, *callee.split(".")]
        rule = {
            "id": f"local.require-{argument}.{callee}",
            "message": f"Pass an explicit {argument}= keyword to {callee}().",
            "patterns": [
                {"pattern": f"{callee}(...)"},
                {"pattern-not": f"{callee}(..., {argument}=$VALUE, ...)"},
            ],
        }
    elif forbidden_keyword:
        argument, value, callee = forbidden_keyword.groups()
        names = [argument, *callee.split(".")]
        if keyword.iskeyword(value) and value not in {"True", "False", "None"}:
            raise ValueError("Use a literal number, True, False, None, or a valid identifier.")
        rule = {
            "id": f"local.forbid-{argument}-{value}.{callee}",
            "message": f"Do not pass {argument}={value} to {callee}().",
            "pattern": f"{callee}(..., {argument}={value}, ...)",
        }
    elif banned or replacement:
        callee = (banned or replacement).groups()[-1]
        alternative = replacement.group(1) if replacement else None
        names = [*callee.split("."), *(alternative.split(".") if alternative else [])]
        if alternative == callee:
            raise ValueError("The replacement must be a different call.")
        message = (
            f"Use {alternative}() instead of {callee}()."
            if alternative
            else f"Do not call {callee}()."
        )
        rule = {
            "id": f"local.avoid.{callee}",
            "message": message,
            "pattern": f"{callee}(...)",
        }
    else:
        raise ValueError(
            'Unsupported comment. Try "Always pass a timeout to client.fetch()", '
            '"Do not call print()", "Use logger.info() instead of print()", or '
            '"Never pass shell=True to subprocess.run()". '
            "Name the call exactly and remove unsupported qualifiers only if they are not needed."
        )
    if any(keyword.iskeyword(part) for part in names):
        raise ValueError("Use valid Python call and keyword names.")
    return {**rule, "languages": ["python"], "severity": "WARNING"}


def preview_rule(
    rule: dict, violation: list[Path], allowed: list[Path]
) -> list[tuple[str, Path, list[int]]]:
    """Scan immutable snapshots of examples; the examples are never executed."""
    examples = [("violation", path) for path in violation] + [("allowed", path) for path in allowed]
    if not violation or not allowed or len(examples) > 20:
        raise ValueError("Supply at least one violation and one allowed example (20 total maximum).")
    with TemporaryDirectory(prefix="secondpass-rule-") as directory:
        root = Path(directory)
        config = root / "rule.yml"
        config.write_text(rule_yaml(rule), encoding="utf-8")
        snapshots = {}
        for index, (label, path) in enumerate(examples):
            if path.as_posix().startswith("//") or path.suffix != ".py" or not path.is_file():
                raise ValueError("Every example must be a local .py file.")
            with path.open("rb") as source:
                body = source.read(_LIMIT + 1)
            if len(body) > _LIMIT or not body.strip():
                raise ValueError(f"Example {path.name!r} must be nonempty and at most 64 KiB.")
            try:
                tree = ast.parse(body)
            except (ValueError, SyntaxError) as exc:
                raise ValueError(f"Example {path.name!r} is not valid Python.") from exc
            if not tree.body:
                raise ValueError(f"Example {path.name!r} must contain Python code.")
            comments = (
                token.string
                for token in tokenize.tokenize(io.BytesIO(body).readline)
                if token.type == tokenize.COMMENT
            )
            if any(
                re.search(r"\b(?:nosemgrep|nosem)\b", comment, re.IGNORECASE)
                for comment in comments
            ):
                raise ValueError(
                    f"Remove the Semgrep suppression from {path.name!r} to test the rule."
                )
            snapshot = (root / f"example_{index}.py").resolve()
            snapshot.write_bytes(body)
            snapshots[snapshot] = (label, path, [])
        try:
            findings = run_static_scan([str(x) for x in snapshots], config_path=config)
        except ScanError as exc:
            raise ValueError(
                "Rule preview incomplete. No rule saved. Run secondpass doctor."
            ) from exc
        for finding in findings:
            target = Path(finding["path"]).resolve()
            if target not in snapshots or finding["rule_id"] != rule["id"]:
                raise ValueError("Rule preview received unexpected results. No rule saved.")
            snapshots[target][2].append(finding["line"])
        return [(label, path, sorted(set(lines))) for label, path, lines in snapshots.values()]


def rule_yaml(rule: dict) -> str:
    """JSON is a YAML subset accepted by the same local Semgrep scanner."""
    return json.dumps({"rules": [rule]}, indent=2) + "\n"
