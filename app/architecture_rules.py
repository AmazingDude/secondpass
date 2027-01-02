"""Keyless, source-only checks for explicit Python import boundaries."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

from app.schema import Finding
from app.multifile import discover_python_files


def _module_for(path: Path, root: Path) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _matches(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def _resolved(module: str, root: Path) -> bool:
    base = root.joinpath(*module.split("."))
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def _import_targets(node: ast.Import | ast.ImportFrom, source_module: str, is_package: bool) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if not node.level:
        base = node.module or ""
    else:
        package = source_module.split(".") if is_package and source_module else source_module.split(".")[:-1]
        if node.level > len(package):
            return []
        base = ".".join(package[: len(package) - node.level + 1] +
                        (node.module.split(".") if node.module else []))
    return [base + "." + alias.name if base else alias.name for alias in node.names]


def _finding(path: str, line: int, snippet: str, rule_id: str, target: str) -> dict[str, Any]:
    finding = Finding(
        finding_type="dependency_direction",
        evidence=f"{path}:{line}: {snippet}",
        confidence=100,
        suggested_fix=f"Remove the forbidden import of {target} or move shared code to an allowed layer.",
        detection_method="static_rule",
    )
    return {**finding.model_dump(), "path": path, "line": line,
            "snippet": snippet, "rule_id": rule_id}


def review_import_boundaries(path: str | Path, *, config: str | Path) -> dict[str, Any]:
    """Check local Python files without importing or executing them.

    Config is JSON: {"forbidden": [{"source": "services", "target": "web",
    "rule_id": "no-services-web"}]}. Prefixes are dotted module names relative
    to the scanned project root. Broken relative imports and parse/read failures
    are reported as incomplete coverage, never as a clean result.
    """
    raw_target = Path(path)
    if raw_target.is_symlink():
        raise ValueError("Target file or directory must not be a symlink")
    target = raw_target.resolve()
    root = target if target.is_dir() else Path(config).resolve().parent
    if not target.is_relative_to(root):
        raise ValueError("Target file must be inside the config's project directory")
    raw = json.loads(Path(config).read_text(encoding="utf-8"))
    contracts = raw.get("forbidden") if isinstance(raw, dict) else None
    if not isinstance(contracts, list) or not contracts:
        raise ValueError("Config needs a nonempty 'forbidden' list")
    for contract in contracts:
        if not isinstance(contract, dict) or any(
            not isinstance(contract.get(key), str) or not contract[key]
            for key in ("source", "target", "rule_id")
        ):
            raise ValueError("Each contract needs source, target, and rule_id strings")
    paths = sorted(discover_python_files(root)[0]) if target.is_dir() else [target]
    findings: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    for file in paths:
        relative = file.relative_to(root).as_posix()
        source_module = _module_for(file, root)
        try:
            source = file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=relative)
        except (OSError, UnicodeError, SyntaxError) as exc:
            incomplete.append({"path": relative, "line": getattr(exc, "lineno", None),
                               "reason": f"{type(exc).__name__}: {exc}"})
            continue
        lines = source.splitlines()
        import_module_names = {
            alias.asname or alias.name
            for statement in ast.walk(tree)
            if isinstance(statement, ast.ImportFrom) and statement.module == "importlib"
            for alias in statement.names if alias.name == "import_module"
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and (
                isinstance(node.func, ast.Name) and node.func.id in {"__import__", *import_module_names} or
                isinstance(node.func, ast.Attribute) and node.func.attr == "import_module"
            ):
                incomplete.append({"path": relative, "line": node.lineno,
                                   "reason": "Dynamic import requires review"})
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            targets = _import_targets(node, source_module, file.name == "__init__.py")
            if isinstance(node, ast.ImportFrom) and node.level and not targets:
                incomplete.append({"path": relative, "line": node.lineno,
                                   "reason": "Relative import escapes the project root"})
            snippet = "\n".join(lines[node.lineno - 1:node.end_lineno]).strip()
            for imported in targets:
                # 'from package import name' can refer to an attribute of package.
                # Resolve the longest real module prefix without losing the package.
                parts = imported.split(".")
                resolved = next((".".join(parts[:n]) for n in range(len(parts), len(parts) - (2 if isinstance(node, ast.ImportFrom) and node.module else 1), -1) if n > 0
                                 if _resolved(".".join(parts[:n]), root)), None)
                if resolved is None:
                    if isinstance(node, ast.ImportFrom) and node.level:
                        incomplete.append({"path": relative, "line": node.lineno,
                                           "reason": f"Unresolved import: {imported}"})
                    continue
                for contract in contracts:
                    if _matches(source_module, contract["source"]) and _matches(resolved, contract["target"]):
                        findings.append(_finding(relative, node.lineno, snippet,
                                                 contract["rule_id"], resolved))
    return {"coverage_status": "inconclusive" if incomplete else "ok",
            "findings": findings, "finding_count": len(findings),
            "incomplete": incomplete, "files_checked": len(paths)}
