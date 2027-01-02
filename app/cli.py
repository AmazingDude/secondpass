"""Command-line interface for secondpass."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

import typer
from rich.console import Console, Group
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text
from typer.core import TyperCommand

from app.gitdiff import GitDiffError, collect_diff_selection
from app.multifile import FileSelection, review_python_files, select_python_files
from app.progress import ReviewProgress

app = typer.Typer(
    name="secondpass",
    help="Executable code-review memory and policy guardrails for AI coding agents and PRs.",
    no_args_is_help=True,
)
console = Console()


class ReviewMode(str, Enum):
    assisted = "assisted"
    static = "static"


class OutputFormat(str, Enum):
    text = "text"
    json = "json"
    markdown = "markdown"


@app.callback()
def main() -> None:
    """Executable code-review memory and policy guardrails."""


@app.command("architecture-check")
def architecture_check(
    path: Path = typer.Argument(..., exists=True, readable=True),
    config: Path = typer.Option(..., "--config", exists=True, dir_okay=False, readable=True),
    json_output: bool = typer.Option(False, "--json"),
    fail_on_findings: bool = typer.Option(False, "--fail-on-findings"),
) -> None:
    """Check local Python import boundaries without model keys or code execution."""
    from app.architecture_rules import review_import_boundaries

    try:
        report = review_import_boundaries(path, config=config)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        typer.echo(f"Architecture check could not start: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    if json_output:
        typer.echo(json.dumps(report))
    else:
        typer.echo(f"Import boundary coverage: {report['coverage_status']}")
        for finding in report["findings"]:
            typer.echo(f"{finding['rule_id']}: {finding['evidence']}")
        for item in report["incomplete"]:
            typer.echo(f"{item['path']}:{item['line']}: {item['reason']}")
    if report["coverage_status"] == "inconclusive":
        raise typer.Exit(code=2)
    if fail_on_findings and report["finding_count"]:
        raise typer.Exit(code=1)


@app.command("rule-draft")
def rule_draft_cmd(
    comment: str = typer.Argument(..., help="A review comment about a Python function call."),
    violation: list[Path] = typer.Option(
        ..., "--violation", help="Python example that should match; repeatable.",
    ),
    allowed: list[Path] = typer.Option(
        ..., "--allowed", help="Python example that should not match; repeatable.",
    ),
    save: Path | None = typer.Option(
        None, "--save", help="Save to a new .yml/.yaml file only after examples pass.",
    ),
) -> None:
    """Draft and test a local rule from a supported PR comment. No API key needed."""
    from app.rule_draft import draft_rule, preview_rule, rule_yaml

    try:
        if save is not None:
            if save.as_posix().startswith("//") or save.suffix not in {".yaml", ".yml"}:
                raise ValueError("--save must be a local .yml or .yaml file.")
            if save.exists():
                raise ValueError("Output file already exists; choose a new name.")
        rule = draft_rule(comment)
        results = preview_rule(rule, violation, allowed)
        typer.echo(f"Rule: {rule['message']}")
        for expectation, path, lines in results:
            name = json.dumps(path.name, ensure_ascii=True)[1:-1]
            if lines:
                locations = ", ".join(f"{name}:{line}" for line in lines)
                typer.echo(f"  {expectation}: {locations}")
            else:
                typer.echo(f"  {expectation}: {name}: no matches")
        if any(bool(lines) != (kind == "violation") for kind, _, lines in results):
            raise ValueError("Examples did not behave as expected. No rule saved.")
        typer.echo("Every supplied example behaved as expected.")
        if save is None:
            typer.echo(rule_yaml(rule), nl=False)
            typer.echo("Preview only. Re-run with --save <new-file.yml> to use this rule.")
        else:
            save.parent.mkdir(parents=True, exist_ok=True)
            with save.open("x", encoding="utf-8", newline="\n") as output:
                output.write(rule_yaml(rule))
            typer.echo(f"Rule saved to {save}. Use it with review --mode static --rules.")
    except (OSError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command()
def doctor() -> None:
    """Inspect local packages, the Semgrep launcher and state paths."""
    import sqlite3
    import sys
    from importlib.metadata import PackageNotFoundError, version

    from app.scanner import resolve_semgrep

    problems = False
    install_commands: list[str] = []
    table = Table(title="SecondPass local setup inventory")
    table.add_column("Item")
    table.add_column("Local observation", overflow="fold")
    try:
        package_version = version("secondpass")
    except PackageNotFoundError:
        package_version = "distribution metadata unavailable (source checkout)"
    table.add_row("SecondPass", Text(package_version))
    table.add_row("Python", Text(sys.version.split()[0]))
    table.add_row("SQLite linked runtime", Text(sqlite3.sqlite_version))
    for label, package, required in (
        ("Semgrep package", "semgrep", True),
        ("Provider SDK package", "openai", True),
        ("Lesson memory package", "chromadb", False),
        ("Web search package", "tavily-python", True),
    ):
        try:
            observation = version(package)
        except PackageNotFoundError:
            problems = problems or required
            observation = "missing" if required else "not installed (optional)"
            install_commands.append(f"python -m pip install {package}")
        table.add_row(label, Text(observation))
    try:
        resolve_semgrep()
    except FileNotFoundError:
        problems = True
        table.add_row("Semgrep launcher", Text(
            "not found beside Python or on PATH. Check the Semgrep installation."
        ))
    else:
        table.add_row("Semgrep launcher", Text("found"))
    state_paths = None
    try:
        from app.state_paths import DEFAULT_STATE_PATHS
    except ValueError:
        problems = True
        table.add_row("State paths", Text("SECONDPASS_DATA_DIR must be an absolute path."))
    else:
        state_paths = DEFAULT_STATE_PATHS
    console.print(table)
    if state_paths is not None:
        for label, path in (
            ("Review database", state_paths.review_db),
            ("Lesson memory", state_paths.memory_dir),
            ("Hook log", state_paths.tool_log),
        ):
            console.print(Text(f"{label}: {path}"), soft_wrap=True)
    if install_commands:
        console.print("To install listed packages in the same Python environment:")
        for command in install_commands:
            console.print(Text(command))
    console.print(
        "Inventory only: runtime startup, credentials, network access, "
        "security patch provenance and state writability are not tested. "
        "No stores were opened and no .env file was loaded.",
        markup=False,
        highlight=False,
    )
    if problems:
        raise typer.Exit(code=1)


def _local_display_path(path: Path) -> str:
    try:
        return str(path.relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def _static_exit_code(*, incomplete: bool, finding_count: int, fail_on_findings: bool) -> int:
    if fail_on_findings:
        if incomplete:
            return 2
        return 1 if finding_count > 0 else 0
    return 1 if incomplete else 0


def _render_scan_detail(finding: dict[str, Any]) -> Panel:
    scan = finding.get("finding") or {}
    structured = finding.get("structured_finding") or {}
    body = Text()
    body.append("Type: ", style="bold")
    body.append(f"{structured.get('finding_type', scan.get('rule_id', ''))}\n")
    body.append("Detection: ", style="bold")
    body.append(f"{structured.get('detection_method', 'unknown')}\n")
    body.append("Confidence: ", style="bold")
    body.append(f"{structured.get('confidence', 'n/a')}%\n")
    body.append("Rule: ", style="bold")
    body.append(f"{scan.get('rule_id', '')}\n")
    body.append("Severity: ", style="bold")
    body.append(f"{scan.get('severity', '')}\n")
    body.append("Location: ", style="bold")
    body.append(f"{scan.get('path', '')}:{scan.get('line', '')}\n\n")
    body.append("Message\n", style="bold cyan")
    body.append(f"{scan.get('message', '')}\n\n")
    body.append("Snippet\n", style="bold cyan")
    body.append(str(scan.get("snippet", "") or "(none)"))
    return Panel(body, title="Scan detail", border_style="cyan", padding=(1, 2))


def _render_memory(finding: dict[str, Any]) -> Panel:
    match = finding.get("memory_match")
    if not match:
        return Panel(
            Text("No memory lesson matched.", style="dim"),
            title="Matched memory lesson",
            border_style="magenta",
            padding=(1, 2),
        )

    confidence = match.get("confidence")
    distance = match.get("distance")
    confidence_text = (
        f"{confidence:.4f}" if isinstance(confidence, (int, float)) else "n/a"
    )
    distance_text = f"{distance:.4f}" if isinstance(distance, (int, float)) else "n/a"

    body = Text()
    body.append("ID: ", style="bold")
    body.append(f"{match.get('id', '')}\n")
    body.append("Type: ", style="bold")
    body.append(f"{match.get('type', '')}\n")
    body.append("Confidence: ", style="bold")
    body.append(f"{confidence_text}")
    body.append(f"  (distance={distance_text})\n\n")
    body.append("Pattern\n", style="bold magenta")
    body.append(f"{match.get('pattern', '')}\n\n")
    body.append("Remembered fix\n", style="bold magenta")
    body.append(f"{match.get('fix', '')}\n\n")
    body.append("Source: ", style="bold")
    body.append(str(match.get("source", "") or ""))
    return Panel(
        body,
        title="Matched memory lesson",
        border_style="magenta",
        padding=(1, 2),
    )


def _render_web_context(finding: dict[str, Any]) -> Panel:
    results = finding.get("web_context") or []
    if not results:
        return Panel(
            Text("No web context used.", style="dim"),
            title="Web context",
            border_style="blue",
            padding=(1, 2),
        )

    blocks: list[Any] = []
    for index, hit in enumerate(results, start=1):
        block = Text()
        block.append(f"{index}. ", style="bold")
        block.append(f"{hit.get('title', '')}\n", style="bold")
        block.append(f"{hit.get('url', '')}\n", style="blue underline")
        block.append(str(hit.get("snippet", "") or ""))
        blocks.append(block)
        if index < len(results):
            blocks.append(Text(""))
    return Panel(
        Group(*blocks),
        title="Web context",
        border_style="blue",
        padding=(1, 2),
    )


def _render_llm_analysis(finding: dict[str, Any]) -> Panel:
    structured = finding.get("structured_finding") or {}
    explanation = str(finding.get("explanation") or "").strip() or "(none)"
    suggested_fix = (
        str(
            structured.get("suggested_fix")
            or finding.get("suggested_fix")
            or ""
        ).strip()
        or "(none)"
    )
    body = Text()
    body.append("Explanation\n", style="bold green")
    body.append(f"{explanation}\n\n")
    body.append("Suggested fix\n", style="bold green")
    body.append(suggested_fix)
    return Panel(
        body,
        title="LLM analysis",
        border_style="green",
        padding=(1, 2),
    )


def _display_report(report: dict[str, Any]) -> None:
    console.print()
    header = Text()
    header.append("secondpass review\n", style="bold")
    header.append(f"Path: {report.get('path', '')}\n")
    header.append(f"Provider: {report.get('provider', 'unknown')}")
    if report.get("model"):
        header.append(f"  Model: {report['model']}")
    header.append(f"\nFindings reviewed: {report.get('finding_count', 0)}")
    header.append(
        f"\nAccepted: {report.get('accepted_count', 0)}",
        style="green",
    )
    header.append(
        f"  Needs your review: {report.get('needs_review_count', 0)}",
        style="yellow",
    )
    if report.get("gate_threshold") is not None:
        header.append(f"  Gate: >={report['gate_threshold']}%", style="dim")
    if report.get("diff_mode"):
        header.append(f"\nDiff mode: {report['diff_mode']}")
        changed = report.get("changed_files") or []
        header.append(f"\nChanged files: {len(changed)}")
        filtered_out = int(report.get("filtered_out_findings") or 0)
        if filtered_out:
            header.append(
                f"\nFiltered out (outside changed lines): {filtered_out}",
                style="dim",
            )
    if report.get("static_scan_error"):
        err = str(report["static_scan_error"])
        header.append(
            f"\n{err}" if err.lower().startswith("semgrep") else f"\nStatic scan error (continued): {err}",
            style="yellow",
        )
    elif report.get("used_logic_fallback") and report.get("inconclusive"):
        header.append(
            "\nLogic review used — selected scope is incomplete",
            style="yellow",
        )
    elif report.get("used_logic_fallback") and report.get("no_issues"):
        header.append(
            "\nStatic scan empty — logic review found no issues",
            style="green",
        )
    elif report.get("used_logic_fallback"):
        header.append(
            "\nStatic scan empty — used logic-review fallback",
            style="dim",
        )
    elif report.get("used_logic_review") and not report.get("static_scan_empty"):
        header.append(
            "\nStatic scan + logic review (additive)",
            style="dim",
        )
    elif report.get("static_scan_empty"):
        header.append("\nStatic scan reported no issues", style="dim")

    if report.get("inconclusive"):
        header.append(
            f"\nCoverage: inconclusive — {report.get('message') or 'logic review incomplete'}",
            style="yellow",
        )
    if report.get("claim_unverified"):
        header.append(
            "\nEvidence bar not met — Security claims did not survive category filtering.",
            style="yellow",
        )
    if report.get("source_truncated"):
        note = report.get("source_truncated_note") or (
            "Logic review input was truncated."
        )
        header.append(f"\n{note}", style="yellow")

    console.print(Panel.fit(header, border_style="white"))

    accepted = report.get("accepted")
    if accepted is None:
        accepted = report.get("findings") or []
    needs_review = report.get("needs_review") or []
    if not accepted and not needs_review:
        console.print()
        if report.get("inconclusive"):
            title, style = "Review incomplete", "yellow"
        elif report.get("claim_unverified"):
            title, style = "Evidence bar not met", "yellow"
        else:
            title, style = "No issues found", "green"
        if report.get("diff_mode"):
            filtered_out = int(report.get("filtered_out_findings") or 0)
            detail = str(report.get("message") or "").strip()
            if not detail:
                detail = (
                    "No findings on the changed lines."
                    if filtered_out
                    else "No reviewable findings in the selected diff."
                )
            if filtered_out and "outside" not in detail.lower():
                detail += f"\n({filtered_out} finding(s) were outside the changed line ranges.)"
            console.print(
                Panel(
                    Text(detail, style=style),
                    title=title,
                    border_style=style,
                    padding=(1, 2),
                )
            )
        else:
            detail = str(report.get("message") or "").strip()
            if not detail:
                if report.get("inconclusive"):
                    detail = "inconclusive — logic review could not complete"
                elif report.get("used_logic_fallback") or report.get("used_logic_review"):
                    detail = "No security issues found."
                else:
                    detail = (
                        "Nothing to review.\n"
                        "Semgrep reported no issues and there was no source "
                        "content for a logic fallback."
                    )
            console.print(
                Panel(
                    Text(detail, style=style),
                    title=title,
                    border_style=style,
                    padding=(1, 2),
                )
            )
        return

    _display_finding_bucket(
        accepted,
        label="Accepted finding",
        rule_style="green",
    )
    _display_finding_bucket(
        needs_review,
        label="Needs your review",
        rule_style="yellow",
    )

    failures = int(report.get("tool_call_failures") or 0)
    if failures:
        console.print(
            f"\n[yellow]Note:[/yellow] {failures} tool-call formatting "
            "failure(s) were retried during this run."
        )


def _display_finding_bucket(
    findings: list[dict[str, Any]],
    *,
    label: str,
    rule_style: str,
) -> None:
    for index, item in enumerate(findings, start=1):
        scan = item.get("finding") or {}
        structured = item.get("structured_finding") or {}
        confidence = structured.get("confidence", "n/a")
        console.print()
        console.print(
            Rule(
                f"{label} {index}/{len(findings)} — "
                f"{structured.get('finding_type', scan.get('rule_id', 'unknown'))} "
                f"({confidence}% confidence)",
                style=rule_style,
            )
        )
        console.print(_render_scan_detail(item))
        console.print(_render_memory(item))
        console.print(_render_web_context(item))
        console.print(_render_llm_analysis(item))
        if item.get("saved_lesson_id"):
            console.print(
                f"[green]Saved new lesson:[/green] {item['saved_lesson_id']}"
            )


def _render_architecture_finding(item: dict[str, Any]) -> Panel:
    structured = item.get("structured_finding") or {}
    body = Text()
    body.append("Type: ", style="bold")
    body.append(f"{structured.get('finding_type', '')}\n")
    body.append("Confidence: ", style="bold")
    body.append(f"{structured.get('confidence', 'n/a')}%\n\n")
    body.append("Evidence\n", style="bold cyan")
    body.append(f"{structured.get('evidence', '') or '(none)'}\n\n")
    body.append("Suggested fix\n", style="bold green")
    body.append(str(structured.get("suggested_fix", "") or "(none)"))
    return Panel(body, title="Architecture finding", border_style="cyan", padding=(1, 2))


def _display_architecture_report(report: dict[str, Any]) -> None:
    console.print()
    header = Text()
    header.append("Architecture review\n", style="bold")
    header.append(f"Path: {report.get('path', '')}\n")
    header.append(f"Findings reviewed: {report.get('finding_count', 0)}")
    header.append(f"\nAccepted: {report.get('accepted_count', 0)}", style="green")
    header.append(
        f"  Needs your review: {report.get('needs_review_count', 0)}",
        style="yellow",
    )
    if report.get("gate_threshold") is not None:
        header.append(f"  Gate: >={report['gate_threshold']}%", style="dim")
    context_files = report.get("context_files") or []
    if context_files:
        header.append(
            f"\nCross-file context: {len(context_files)} related file(s)",
            style="dim",
        )
    console.print(Panel.fit(header, border_style="white"))

    if report.get("skipped"):
        console.print(
            Panel(
                Text(str(report.get("message") or ""), style="yellow"),
                title="Architecture review skipped",
                border_style="yellow",
                padding=(1, 2),
            )
        )
        return

    accepted = report.get("accepted") or []
    needs_review = report.get("needs_review") or []
    if not accepted and not needs_review:
        claim_unverified = bool(report.get("claim_unverified"))
        if report.get("inconclusive"):
            title, style = "Review incomplete", "yellow"
            fallback = "inconclusive — Architecture review could not complete."
        elif claim_unverified:
            title, style = "Evidence bar not met", "yellow"
            fallback = (
                "Architecture flagged a possible issue that didn't meet the "
                "evidence bar — see audit trail."
            )
        else:
            title, style = "No issues found", "green"
            fallback = "No architecture issues found."
        message = str(report.get("message") or fallback)
        console.print()
        console.print(
            Panel(
                Text(message, style=style),
                title=title,
                border_style=style,
                padding=(1, 2),
            )
        )
        return

    for label, bucket, style in (
        ("Accepted finding", accepted, "green"),
        ("Needs your review", needs_review, "yellow"),
    ):
        for index, item in enumerate(bucket, start=1):
            structured = item.get("structured_finding") or {}
            console.print()
            console.print(
                Rule(
                    f"{label} {index}/{len(bucket)} — "
                    f"{structured.get('finding_type', 'unknown')} "
                    f"({structured.get('confidence', 'n/a')}% confidence)",
                    style=style,
                )
            )
            console.print(_render_architecture_finding(item))


def _display_combined_summary(report: dict[str, Any]) -> None:
    summary = report.get("summary") or {}
    header = Text()
    header.append("secondpass supervisor\n", style="bold")
    header.append(f"Path: {report.get('path', '')}\n")
    workers = summary.get("workers_run") or []
    header.append(f"Workers: {', '.join(workers) or 'none'}\n")
    header.append(
        f"Overall accepted: {summary.get('accepted_count', 0)}",
        style="green",
    )
    header.append(
        f"  Needs your review: {summary.get('needs_review_count', 0)}",
        style="yellow",
    )
    if summary.get("gate_threshold") is not None:
        header.append(f"  Gate: >={summary['gate_threshold']}%", style="dim")
    header.append(
        f"\nSecurity: {summary.get('security_accepted', 0)} accepted / "
        f"{summary.get('security_needs_review', 0)} needs review"
    )
    if summary.get("architecture_skipped"):
        header.append("\nArchitecture: skipped", style="dim")
    else:
        header.append(
            f"\nArchitecture: {summary.get('architecture_accepted', 0)} accepted / "
            f"{summary.get('architecture_needs_review', 0)} needs review"
        )
    persisted = summary.get("persisted_review_ids") or report.get("persisted_review_ids")
    job_id = summary.get("job_id") or report.get("job_id")
    if job_id:
        header.append(f"\nAudit job_id: {job_id}", style="dim")
        header.append(
            f"\nAudit: secondpass audit {job_id}",
            style="dim",
        )
    if persisted:
        security_id = persisted.get("security")
        architecture_id = persisted.get("architecture")
        if security_id is not None:
            header.append(
                f"\nSecurity review id: {security_id}",
                style="cyan",
            )
        if architecture_id is not None:
            header.append(
                f"\nArchitecture review id: {architecture_id}",
                style="dim",
            )
        decide_id = security_id if security_id is not None else architecture_id
        if decide_id is not None:
            header.append(
                f"\nDecide: python -m app.cli decide --review-id {decide_id} "
                "--index 0 --accept|--reject --reason \"...\"",
                style="dim",
            )
    console.print()
    console.print(Panel.fit(header, border_style="white"))


def _display_file_selection(selection: FileSelection) -> None:
    """Print discovery/filter/cap counts and the exact selected relative paths."""
    console.print(f"[bold]Directory review[/bold] root={selection.root}")
    init_note = ""
    if not selection.include_init and selection.skipped_init_count:
        init_note = " (default; use --include-init)"
    console.print(
        f"discovered={selection.discovered_count}  "
        f"junk_dirs_pruned={selection.junk_dirs_pruned}  "
        f"skipped_init={selection.skipped_init_count}{init_note}  "
        f"skipped_trivial={selection.skipped_trivial_count}  "
        f"include_filtered={selection.skipped_include_count}  "
        f"exclude_filtered={selection.skipped_exclude_count}  "
        f"eligible={selection.eligible_count}  "
        f"selected={selection.selected_count}"
        + ("  capped=yes" if selection.capped else "  capped=no")
    )
    if not selection.include_init:
        console.print(
            "[dim]Default excludes __init__.py under a file cap "
            "(low expected Security/Architecture signal); "
            "pass --include-init to opt in. Trivial empty/comment/"
            "docstring-only modules are always skipped.[/dim]"
        )
    if selection.selected:
        console.print(
            f"[bold]Selected Python files[/bold] "
            f"({selection.selected_count} file(s), execution order):"
        )
        for relative in selection.relative_selected():
            console.print(f"  • {relative}")
    else:
        console.print("[yellow]No eligible Python files after filtering.[/yellow]")
    console.print()


def _display_multi_file_summary(aggregate: dict[str, Any], *, root: Path) -> None:
    """Render deterministic code-level totals and one row per selected file."""
    table = Table(title="Multi-file review summary")
    table.add_column("File", overflow="fold")
    table.add_column("Accepted", justify="right", style="green")
    table.add_column("Needs review", justify="right", style="yellow")
    for item in aggregate["files"]:
        item_path = Path(item["path"])
        try:
            display_path = item_path.relative_to(root).as_posix()
        except ValueError:
            display_path = str(item_path)
        table.add_row(
            display_path,
            str(item["accepted_count"]),
            str(item["needs_review_count"]),
        )

    console.print()
    console.print(table)
    console.print(
        "[bold]Merged summary:[/bold] "
        f"{aggregate['file_count']} file(s) | "
        f"[green]{aggregate['accepted_count']} accepted[/green] | "
        f"[yellow]{aggregate['needs_review_count']} needs review[/yellow]"
    )


class _ReviewCommand(TyperCommand):
    """Reject static-mode network paths before Typer resolves or stats them."""

    def make_parser(self, ctx: Any) -> Any:
        parser = super().make_parser(ctx)
        parse_args = parser.parse_args

        def parse_with_local_validation(args: list[str]) -> Any:
            parsed = parse_args(args)
            options = parsed[0]
            if options.get("mode") == ReviewMode.static.value:
                from app.static_review import _validate_local_paths

                inputs = [options[name] for name in ("path", "rules") if options.get(name) is not None]
                try:
                    _validate_local_paths(inputs)
                except ValueError as exc:
                    typer.echo(str(exc), err=True)
                    raise typer.Exit(code=2 if options.get("fail_on_findings") else 1) from exc
            return parsed

        parser.parse_args = parse_with_local_validation
        return parser


@app.command(cls=_ReviewCommand)
def review(
    path: Path | None = typer.Argument(
        None,
        exists=True,
        readable=True,
        resolve_path=True,
        help="File or directory to review. Omit when using --diff.",
    ),
    mode: ReviewMode = typer.Option(
        ReviewMode.assisted, "--mode",
        help="Assisted review (default) or a limited static Python scan without model keys.",
    ),
    rules: Path | None = typer.Option(
        None, "--rules",
        exists=True, file_okay=True, dir_okay=False, readable=True, resolve_path=True,
        help="Local Semgrep rules file for --mode static; replaces the bundled rules.",
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Emit one JSON report for --mode static.",
    ),
    output_format: OutputFormat | None = typer.Option(
        None, "--format",
        help="Output format for --mode static: text, json, or markdown.",
    ),
    fail_on_findings: bool = typer.Option(
        False,
        "--fail-on-findings",
        help=(
            "CI gate for --mode static: exit 1 when rule matches exist, "
            "exit 2 if coverage is incomplete, exit 0 otherwise."
        ),
    ),
    base: str = typer.Option(
        "HEAD",
        "--base",
        help="Git base ref for --mode static --diff (default: HEAD).",
    ),
    diff: bool = typer.Option(
        False,
        "--diff",
        help=(
            "Review files from git diff (staged preferred; unstaged if nothing "
            "is staged) in assisted mode. Static mode checks tracked working-tree Python changes against --base."
        ),
    ),
    max_files: int = typer.Option(
        10,
        "--max-files",
        min=1,
        help=(
            "Max eligible .py files after filters (sorted alphabetically). "
            "Applied only after junk/init/trivial/include/exclude filtering."
        ),
    ),
    workers: int = typer.Option(
        2,
        "--workers",
        min=1,
        help="Concurrent file reviews for a directory; use 1 for sequential.",
    ),
    include_init: bool = typer.Option(
        False,
        "--include-init",
        help=(
            "Include __init__.py files in directory reviews. Default excludes "
            "them under --max-files because Security/Architecture issues "
            "almost never live in package markers (not a claim they are "
            "always safe). Trivial empty/comment/docstring-only inits still "
            "skip even with this flag."
        ),
    ),
    include: list[str] = typer.Option(
        [],
        "--include",
        help=(
            "Repeatable glob of relative POSIX paths to keep "
            '(e.g. --include "architecture/*.py" or --include "**/checkout_handler.py").'
        ),
    ),
    exclude: list[str] = typer.Option(
        [],
        "--exclude",
        help=(
            "Repeatable glob of relative POSIX paths to drop "
            '(e.g. --exclude "tests/**").'
        ),
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        help=(
            "Directory reviews: print full agent/tool stderr traces. "
            "With --workers > 1, each line is prefixed with the short filename. "
            "Single-file reviews always show traces (this flag is unused there)."
        ),
    ),
    memory_enabled: bool = typer.Option(
        True,
        "--memory/--no-memory",
        help="Enable lesson retrieval (default). --no-memory skips store initialization and retrieval.",
    ),
) -> None:
    """Run an assisted review or inspect matches from local static rules."""
    if json_output and mode is not ReviewMode.static:
        typer.echo("--json requires --mode static.", err=True)
        raise typer.Exit(code=2)
    if output_format is not None and mode is not ReviewMode.static:
        typer.echo("--format requires --mode static.", err=True)
        raise typer.Exit(code=2)

    if json_output and output_format not in (None, OutputFormat.json):
        typer.echo("--json conflicts with the selected --format.", err=True)
        raise typer.Exit(code=2)

    selected_format = (
        OutputFormat.json if json_output
        else output_format or OutputFormat.text
    )

    if fail_on_findings and mode is not ReviewMode.static:
        typer.echo("--fail-on-findings requires --mode static.", err=True)
        raise typer.Exit(code=2)
    if base != "HEAD" and (mode is not ReviewMode.static or not diff):
        typer.echo("--base requires --mode static --diff.", err=True)
        raise typer.Exit(code=2)
    if rules is not None and mode is not ReviewMode.static:
        console.print("--rules requires --mode static.", markup=False)
        raise typer.Exit(code=2)
    if mode is ReviewMode.static:
        from app.static_report import format_static_markdown

        if diff:
            if path is not None:
                typer.echo("Use either a Python file or --diff, not both.", err=True)
                raise typer.Exit(code=2)
            from app.decisions import DecisionsFileError
            from app.static_diff import review_static_diff

            try:
                report = review_static_diff(rules=rules, max_files=max_files, base_ref=base)
            except DecisionsFileError as exc:
                typer.echo(f"Error: {exc}", err=True)
                raise typer.Exit(code=2 if fail_on_findings else 1) from exc
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                typer.echo(
                    "Static diff could not start. Check Git, base ref and the local rules file.",
                    err=True,
                )
                raise typer.Exit(code=2 if fail_on_findings else 1) from exc
            coverage = report["coverage_status"]
            incomplete = coverage == "inconclusive"
            if selected_format is OutputFormat.json:
                typer.echo(json.dumps(report))
            elif selected_format is OutputFormat.markdown:
                typer.echo(format_static_markdown(report), nl=False)
            else:
                status = {
                    "ok": "complete",
                    "inconclusive": "incomplete",
                    "not_applicable": "nothing reviewed",
                }[coverage]
                console.print(
                    f"Result: {status} (local Python changes against {base})",
                    markup=False,
                )
                console.print(
                    f"Rule matches on changed lines: {report['finding_count']}",
                    markup=False,
                )
                if report.get("suppressed_count"):
                    console.print(
                        f"Suppressed by repo decisions: {report['suppressed_count']}",
                        markup=False,
                    )
                if report.get("expired_exceptions"):
                    console.print(
                        f"Expired exceptions requiring re-review: {len(report['expired_exceptions'])}",
                        markup=False,
                    )
                for finding in report["findings"]:
                    console.print(
                        Text(
                            f"{finding['path']}:{finding['line']}  "
                            f"{finding['severity']}  Rule: {finding['rule_id']}"
                        ),
                        soft_wrap=True,
                    )
                    if finding["message"]:
                        console.print(Text(finding["message"]))
                    if finding["snippet"]:
                        console.print(Text(finding["snippet"], style="dim"))
                for skip in report["skipped_files"]:
                    console.print(Text(f"Skipped {skip['path']}: {skip['reason']}"))
                if report["untracked_python_omitted"]:
                    console.print(
                        f"Untracked Python files not checked: {report['untracked_python_omitted']}. "
                        "Add them to Git to include them.",
                        markup=False,
                    )
                if incomplete:
                    console.print(
                        "Coverage is incomplete. Review the omissions and run secondpass doctor if the scanner failed.",
                        markup=False,
                    )
                elif coverage == "not_applicable":
                    console.print(
                        "No tracked Python additions or replacements were checked.",
                        markup=False,
                    )
                console.print(
                    "Only local static rules were run. This is not a verdict on the whole change.",
                    markup=False,
                )
            raise typer.Exit(
                code=_static_exit_code(
                    incomplete=incomplete,
                    finding_count=int(report["finding_count"]),
                    fail_on_findings=fail_on_findings,
                )
            )

        from app.static_review import _validate_local_paths

        try:
            _validate_local_paths([item for item in (path, rules) if item is not None])
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=2 if fail_on_findings else 1) from exc

        if path is not None and path.is_dir():
            from app.decisions import DecisionsFileError
            from app.static_review import review_static_directory

            try:
                report = review_static_directory(
                    path,
                    rules_path=rules,
                    max_files=max_files,
                    include_init=include_init,
                    include=include or (),
                    exclude=exclude or (),
                )
            except DecisionsFileError as exc:
                typer.echo(f"Error: {exc}", err=True)
                raise typer.Exit(code=2 if fail_on_findings else 1) from exc
            except (OSError, ValueError) as exc:
                typer.echo(
                    "Static directory review could not start. Check the directory path, options, and local rules file.",
                    err=True,
                )
                raise typer.Exit(code=2 if fail_on_findings else 1) from exc

            coverage = report["coverage_status"]
            incomplete = bool(report["inconclusive"])
            matches = report["findings"]
            if selected_format is OutputFormat.json:
                typer.echo(json.dumps(report))
            elif selected_format is OutputFormat.markdown:
                typer.echo(format_static_markdown(report), nl=False)
            else:
                status = {
                    "ok": "complete",
                    "inconclusive": "incomplete",
                    "not_applicable": "nothing reviewed",
                }[coverage]
                console.print(f"Result: {status} (directory, static rules only)", markup=False)
                console.print(
                    Text(
                        f"Static mode: local Semgrep rules from {_local_display_path(rules)}."
                        if rules is not None
                        else "Static mode: limited Python rule pack (subprocess.run with shell=True)."
                    ),
                    soft_wrap=True,
                )
                console.print(
                    f"Files scanned: {report['selected_count']} of {report['eligible_count']} eligible "
                    f"({report['discovered_count']} discovered, max {report['max_files']})",
                    markup=False,
                )
                if report["omitted_by_cap"]:
                    console.print(
                        f"Omitted by --max-files cap: {report['omitted_by_cap']} eligible Python file(s). "
                        "Raise --max-files or narrow with --include/--exclude to scan more.",
                        markup=False,
                    )
                skipped_counts = report["skipped_counts"]
                skipped_parts = [
                    f"{skipped_counts[key]} {label}"
                    for key, label in (
                        ("init", "__init__.py"),
                        ("trivial", "trivial"),
                        ("include", "outside --include"),
                        ("exclude", "matched --exclude"),
                    )
                    if skipped_counts.get(key)
                ]
                if skipped_parts:
                    console.print(f"Skipped: {', '.join(skipped_parts)}", markup=False)
                console.print(f"Static rule matches: {report['finding_count']}", markup=False)
                if report.get("suppressed_count"):
                    console.print(
                        f"Suppressed by repo decisions: {report['suppressed_count']}",
                        markup=False,
                    )
                if report.get("expired_exceptions"):
                    console.print(
                        f"Expired exceptions requiring re-review: {len(report['expired_exceptions'])}",
                        markup=False,
                    )
                for match in matches:
                    console.print(
                        Text(
                            f"{match['path']}:{match['line']}  "
                            f"{match['severity']}  Rule: {match['rule_id']}"
                        ),
                        soft_wrap=True,
                    )
                    if match["message"]:
                        console.print(Text(match["message"]))
                    if match["snippet"]:
                        console.print(Text(match["snippet"], style="dim"))
                console.print(
                    "No logic or architecture analysis was performed. This scan is not saved to history.",
                    markup=False,
                )
                if incomplete and report["capped"] and not report["scan_failed"]:
                    console.print(
                        f"Static review incomplete. {report['omitted_by_cap']} eligible Python file(s) were omitted by --max-files. "
                        "Raise --max-files or narrow with --include/--exclude and scan again. "
                        "The match count is not a complete result.",
                        markup=False,
                    )
                elif incomplete and report["capped"]:
                    console.print(
                        f"Static review incomplete. {report['omitted_by_cap']} eligible Python file(s) were omitted by --max-files. "
                        "Raise --max-files or narrow with --include/--exclude. "
                        "Verify Semgrep runs in this environment and can scan the selected files. "
                        "The match count is not a complete result.",
                        markup=False,
                    )
                elif incomplete:
                    console.print(
                        "Static review incomplete. Verify Semgrep runs in this environment and can scan the selected files. "
                        "The match count is not a complete result.",
                        markup=False,
                    )
                elif coverage == "not_applicable":
                    console.print(
                        "No eligible Python files were found to scan.",
                        markup=False,
                    )
                elif matches:
                    console.print("Inspect each match before deciding what to change.", markup=False)
                else:
                    console.print(
                        "Zero matches only means the selected rules did not match."
                        if rules is not None
                        else "Zero matches only means this rule did not match.",
                        markup=False,
                    )
            raise typer.Exit(
                code=_static_exit_code(
                    incomplete=incomplete,
                    finding_count=int(report["finding_count"]),
                    fail_on_findings=fail_on_findings,
                )
            )

        if path is None or not path.is_file() or path.suffix != ".py":
            message = "Static mode requires a Python file, directory, or --diff."
            if selected_format is not OutputFormat.text:
                typer.echo(message, err=True)
            else:
                console.print(message, markup=False)
            raise typer.Exit(code=1)
        from app.static_review import review_static_file

        try:
            report = review_static_file(path, rules_path=rules)
        except (OSError, ValueError):
            report = None
        incomplete = report is None or report["inconclusive"]
        matches = report["findings"] if report is not None else []
        if selected_format is not OutputFormat.text:
            if report is None:
                typer.echo("Static review could not start. Check the Python file and rules path.", err=True)
            elif selected_format is OutputFormat.json:
                typer.echo(json.dumps(report))
            else:
                typer.echo(format_static_markdown(report), nl=False)
            raise typer.Exit(
                code=_static_exit_code(
                    incomplete=incomplete,
                    finding_count=len(matches),
                    fail_on_findings=fail_on_findings,
                )
            )

        status = "incomplete" if incomplete else "complete"
        console.print(f"Result: {status} (one Python file, static rules only)", markup=False)
        console.print(
            Text(
                f"Static mode: local Semgrep rules from {_local_display_path(rules)}."
                if rules is not None
                else "Static mode: limited Python rule pack (subprocess.run with shell=True)."
            ),
            soft_wrap=True,
        )
        console.print(f"Static rule matches: {len(matches)}", markup=False)
        for match in matches:
            console.print(
                Text(
                    f"{_local_display_path(Path(match['path']))}:{match['line']}  "
                    f"{match['severity']}  Rule: {match['rule_id']}"
                ),
                soft_wrap=True,
            )
            if match["message"]:
                console.print(Text(match["message"]))
            if match["snippet"]:
                console.print(Text(match["snippet"], style="dim"))
        console.print(
            "No logic or architecture analysis was performed. This scan is not saved to history.",
            markup=False,
        )
        if incomplete:
            console.print(
                "Static review incomplete. Verify Semgrep runs in this environment and can scan the selected file. "
                "The match count is not a complete result.",
                markup=False,
            )
            raise typer.Exit(code=2 if fail_on_findings else 1)
        if matches:
            console.print("Inspect each match before deciding what to change.", markup=False)
        else:
            console.print(
                "Zero matches only means the selected rules did not match."
                if rules is not None
                else "Zero matches only means this rule did not match.",
                markup=False,
            )
        if fail_on_findings and matches:
            raise typer.Exit(code=1)
        return
    if diff and path is not None:
        console.print(
            "[bold red]Error:[/bold red] Use either `review <path>` or "
            "`review --diff`, not both.",
            highlight=False,
        )
        raise typer.Exit(code=1)
    if not diff and path is None:
        console.print(
            "[bold red]Error:[/bold red] Provide a path or pass --diff.",
            highlight=False,
        )
        raise typer.Exit(code=1)

    combined_report: dict[str, Any] | None = None
    security_report: dict[str, Any] | None = None
    try:
        from app.agent import review_changed_files
        from app.hooks import live_stderr_scope
        from app.supervisor import supervise_review

        if diff:
            selection = collect_diff_selection()
            if not selection.files:
                console.print(
                    Panel(
                        Text(
                            f"No reviewable files in the selected {selection.mode} diff.\n"
                            "No analysis was performed; this is not a clean review.",
                            style="yellow",
                        ),
                        title="Nothing reviewed",
                        border_style="yellow",
                        padding=(1, 2),
                    )
                )
                return

            console.print(
                f"[bold]Starting diff review[/bold] "
                f"([cyan]{selection.mode}[/cyan], "
                f"{len(selection.files)} file(s))\n"
                "[dim]Whole files are scanned for context; only findings on "
                "changed lines are reported. Progress updates below; "
                "tool traces go to stderr. Architecture is Security-only "
                "in --diff mode.[/dim]\n"
            )
            for changed in selection.files:
                ranges = ", ".join(f"{start}-{end}" for start, end in changed.ranges) or "n/a"
                console.print(f"  • {changed.path}  [dim]lines {ranges}[/dim]")
            console.print()
            with ReviewProgress(console) as on_stage:
                security_report = review_changed_files(
                    selection.files,
                    mode=selection.mode,
                    on_stage=on_stage,
                    memory_enabled=memory_enabled,
                )
        elif path is not None and path.is_dir():
            selection = select_python_files(
                path,
                max_files=max_files,
                include_init=include_init,
                include=include,
                exclude=exclude,
            )
            _display_file_selection(selection)
            if not selection.selected:
                return

            root = selection.root

            def _on_file_start(file_path: Path, index: int, total: int) -> None:
                rel = file_path.relative_to(root).as_posix()
                console.print(
                    f"[cyan]running[/cyan] {index}/{total} {rel}",
                    highlight=False,
                )

            def _on_file_done(file_path: Path, report: dict[str, Any]) -> None:
                rel = file_path.relative_to(root).as_posix()
                summary = report.get("summary") or {}
                accepted = int(summary.get("accepted_count") or 0)
                needs = int(summary.get("needs_review_count") or 0)
                console.print(
                    f"[green]done[/green]    {rel}  "
                    f"accepted={accepted} needs_review={needs}",
                    highlight=False,
                )

            def _review_one(path_str: str) -> dict[str, Any]:
                label = Path(path_str).name if verbose and workers > 1 else None
                with live_stderr_scope(enabled=verbose, file_label=label):
                    return supervise_review(path_str, memory_enabled=memory_enabled)

            if not verbose:
                console.print(
                    "[dim]Quiet mode (default): per-file status only. "
                    "Pass --verbose for full agent/tool traces.[/dim]\n"
                )

            aggregate = review_python_files(
                selection.selected,
                workers=workers,
                review_one=_review_one,
                on_file_start=_on_file_start,
                on_file_done=_on_file_done,
            )
            _display_multi_file_summary(aggregate, root=selection.root)
            return
        else:
            console.print(
                f"[bold]Starting review of[/bold] {path}\n"
                "[dim]Supervisor runs Security then Architecture; "
                "stage progress below; tool traces go to stderr.[/dim]\n"
            )
            with ReviewProgress(console) as on_stage:
                combined_report = supervise_review(
                    str(path), on_stage=on_stage, memory_enabled=memory_enabled,
                )
    except (GitDiffError, ValueError, RuntimeError) as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}", highlight=False)
        raise typer.Exit(code=1) from exc
    except Exception as exc:  # noqa: BLE001 — surface unexpected agent failures cleanly
        console.print(f"[bold red]Review failed:[/bold red] {exc}", highlight=False)
        raise typer.Exit(code=1) from exc

    if combined_report is not None:
        _display_combined_summary(combined_report)
        _display_report(combined_report.get("security") or {})
        architecture = combined_report.get("architecture")
        if architecture is not None:
            _display_architecture_report(architecture)
    elif security_report is not None:
        _display_report(security_report)


@app.command("search-memory")
def search_memory_cmd(
    query: str = typer.Argument(..., help="Natural-language query to search lessons."),
    n_results: int = typer.Option(3, "--n-results", "-n", help="Max lessons to return."),
) -> None:
    """Search the persistent security lesson memory."""
    from app.memory import MissingMemoryDependencyError, search_memory, seed_memory

    try:
        seeded = seed_memory()
        matches = search_memory(query, n_results=n_results)
    except MissingMemoryDependencyError as exc:
        console.print(Text(str(exc)), soft_wrap=True)
        raise typer.Exit(code=1) from None
    if seeded:
        console.print(f"Seeded {seeded} lesson(s) into memory.")

    if not matches:
        console.print("No lessons found. Seed memory first or add findings.")
        raise typer.Exit(code=1)

    table = Table(title=f'Memory matches for "{query}"')
    table.add_column("ID")
    table.add_column("Type", overflow="fold")
    table.add_column("Pattern", overflow="fold")
    table.add_column("Fix", overflow="fold")
    table.add_column("Source", overflow="fold")
    table.add_column("Distance", justify="right")

    for match in matches:
        distance = match.get("distance")
        table.add_row(
            str(match.get("id", "")),
            str(match.get("type", "")),
            str(match.get("pattern", "")),
            str(match.get("fix", "")),
            str(match.get("source", "")),
            f"{distance:.4f}" if isinstance(distance, (int, float)) else "",
        )

    console.print(table)


@app.command("search-web")
def search_web_cmd(
    query: str = typer.Argument(..., help="Web search query."),
    max_results: int = typer.Option(
        3,
        "--max-results",
        "-n",
        help="Maximum number of results to return.",
    ),
) -> None:
    """Search the web with Tavily and print normalized results."""
    try:
        from app.websearch import search_web

        results = search_web(query, max_results=max_results)
    except RuntimeError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}", highlight=False)
        raise typer.Exit(code=1) from exc

    if not results:
        console.print("No web results found.")
        raise typer.Exit(code=1)

    table = Table(title=f'Web results for "{query}"')
    table.add_column("Title", overflow="fold")
    table.add_column("URL", overflow="fold")
    table.add_column("Snippet", overflow="fold")

    for result in results:
        table.add_row(result["title"], result["url"], result["snippet"])

    console.print(table)


@app.command()
def decide(
    review_id: int = typer.Option(..., "--review-id", help="Persisted review id from a review run."),
    index: int = typer.Option(
        0,
        "--index",
        "-i",
        help="0-based index into that review's findings list.",
    ),
    reason: str = typer.Option(
        ...,
        "--reason",
        "-r",
        help="Required human reason for the accept/reject decision.",
    ),
    accept: bool = typer.Option(False, "--accept", help="Mark the finding accepted."),
    reject: bool = typer.Option(False, "--reject", help="Mark the finding rejected."),
    linked_fix_commit: str | None = typer.Option(
        None,
        "--fix-commit",
        help="Optional linked fix commit hash.",
    ),
    status: str | None = typer.Option(
        None,
        "--status",
        help="Optional explicit decision status: confirmed, false_positive, accepted_risk, temporary_exception.",
    ),
    expires: str | None = typer.Option(
        None,
        "--expires",
        help="Optional UTC expiry date (YYYY-MM-DD or ISO-8601) for temporary exceptions.",
    ),
) -> None:
    """Record a human accept/reject into SQLite; ACCEPT may also promote a Chroma lesson."""
    if accept == reject:
        console.print(
            "[bold red]Error:[/bold red] Pass exactly one of --accept or --reject.",
            highlight=False,
        )
        raise typer.Exit(code=1)

    parsed_expires: datetime | None = None
    if expires is not None:
        try:
            parsed_expires = datetime.fromisoformat(expires)
            if parsed_expires.tzinfo is None:
                parsed_expires = parsed_expires.replace(tzinfo=timezone.utc)
        except ValueError as exc:
            console.print(
                "[bold red]Error:[/bold red] --expires must be YYYY-MM-DD or ISO-8601.",
                highlight=False,
            )
            raise typer.Exit(code=2) from exc

    from app.verified import record_finding_decision

    try:
        decision = record_finding_decision(
            review_id,
            index,
            accepted=accept,
            reason=reason,
            linked_fix_commit=linked_fix_commit,
            decision_status=status,
            expires_at=parsed_expires,
        )
    except ValueError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}", highlight=False)
        raise typer.Exit(code=1) from exc

    outcome = decision.outcome
    label = "accepted" if outcome.accepted else "rejected"
    body = Text()
    body.append(f"Outcome #{outcome.id}: {label}\n")
    body.append(f"File: {outcome.file_path}\n")
    body.append(f"Review id: {outcome.review_id}\n")
    body.append(f"Type: {outcome.finding.finding_type}\n")
    body.append(f"Reason: {outcome.reason}")

    memory = decision.memory_promotion
    if memory is not None:
        status = str(memory.get("status") or "")
        body.append("\n\nChroma lesson: ")
        if status == "saved":
            body.append(f"saved (id={memory.get('lesson_id')})", style="green")
        elif status == "skipped":
            matched = memory.get("matched_id") or memory.get("lesson_id") or "?"
            reason_text = memory.get("reason") or "near-duplicate / already present"
            body.append(
                f"skipped as duplicate (matched={matched}; {reason_text})",
                style="yellow",
            )
        elif status == "error":
            body.append(
                f"could not be saved — verified outcome kept in SQLite "
                f"({memory.get('error') or memory.get('reason') or 'unknown error'})",
                style="red",
            )
        else:
            body.append(str(memory), style="yellow")
    elif reject:
        body.append("\n\nChroma lesson: not written (rejects stay SQLite-only)", style="dim")

    console.print(
        Panel(
            body,
            title="Verified outcome saved",
            border_style="green" if outcome.accepted else "yellow",
            padding=(1, 2),
        )
    )


@app.command("record-decision")
def record_decision_cmd(
    file_path: str = typer.Option(..., "--file", help="Repo-relative path to the finding file."),
    rule_id: str = typer.Option(..., "--rule-id", help="Rule ID or finding type."),
    status: str = typer.Option(
        ...,
        "--status",
        help="Decision status: confirmed, false_positive, accepted_risk, or temporary_exception.",
    ),
    reason: str = typer.Option(..., "--reason", "-r", help="Required human reason."),
    snippet: str = typer.Option(
        "",
        "--snippet",
        help="Code snippet or evidence text used to compute the stable finding fingerprint.",
    ),
    expires: str | None = typer.Option(
        None,
        "--expires",
        help="Optional UTC expiry date (YYYY-MM-DD or ISO-8601), recommended for temporary_exception.",
    ),
    revoke: bool = typer.Option(
        False,
        "--revoke",
        help="Mark this finding decision revoked so future scans surface the finding again.",
    ),
    repo_root: Path = typer.Option(
        Path("."),
        "--repo-root",
        help="Repository root where .secondpass-decisions.json is stored.",
    ),
) -> None:
    """Record a fingerprinted decision in .secondpass-decisions.json (no API key or DB needed)."""
    from pydantic import ValidationError

    from app.decisions import (
        DecisionsFileError,
        RepoDecision,
        compute_finding_fingerprint,
        save_repo_decision,
    )

    parsed_expires: datetime | None = None
    if expires is not None:
        try:
            parsed_expires = datetime.fromisoformat(expires)
            if parsed_expires.tzinfo is None:
                parsed_expires = parsed_expires.replace(tzinfo=timezone.utc)
        except ValueError as exc:
            typer.echo("Error: --expires must be YYYY-MM-DD or ISO-8601.", err=True)
            raise typer.Exit(code=2) from exc

    fp = compute_finding_fingerprint(file_path=file_path, rule_id=rule_id, evidence=snippet)
    try:
        decision = RepoDecision(
            fingerprint=fp,
            rule_id=rule_id,
            file_path=file_path.replace("\\", "/").lstrip("./"),
            status=status,  # type: ignore[arg-type]
            reason=reason.strip(),
            expires_at=parsed_expires,
            revoked=revoke,
        )
    except ValidationError as exc:
        typer.echo(f"Error: invalid decision ({exc})", err=True)
        raise typer.Exit(code=2) from exc

    try:
        saved_path = save_repo_decision(repo_root.resolve(), decision)
    except DecisionsFileError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(
        f"Recorded {decision.status} for {decision.fingerprint} "
        f"({decision.rule_id} in {decision.file_path}) -> {saved_path}"
    )


@app.command("list-decisions")
def list_decisions_cmd(
    repo_root: Path = typer.Option(
        Path("."),
        "--repo-root",
        help="Repository root containing .secondpass-decisions.json.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit decisions as JSON."),
) -> None:
    """List active and expired repo decisions from .secondpass-decisions.json."""
    from app.decisions import DecisionsFileError, load_repo_decisions, resolve_latest_decisions

    try:
        decisions = list(resolve_latest_decisions(load_repo_decisions(repo_root.resolve())).values())
    except DecisionsFileError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    if json_output:
        typer.echo(json.dumps([item.model_dump(mode="json") for item in decisions], indent=2))
        return
    if not decisions:
        console.print("No repo decisions found in .secondpass-decisions.json.")
        return

    table = Table(title="Repo decisions (.secondpass-decisions.json)")
    table.add_column("Fingerprint")
    table.add_column("Status")
    table.add_column("Rule", overflow="fold")
    table.add_column("File", overflow="fold")
    table.add_column("Expires")
    table.add_column("Reason", overflow="fold")

    for item in decisions:
        state = item.status
        if item.revoked:
            state = f"{state} (revoked)"
        elif item.is_expired():
            state = f"{state} (expired)"
        table.add_row(
            item.fingerprint,
            state,
            item.rule_id,
            item.file_path,
            item.expires_at.date().isoformat() if item.expires_at else "-",
            item.reason,
        )
    console.print(table)


@app.command("list-outcomes")
def list_outcomes_cmd(
    path: Path = typer.Argument(
        ...,
        exists=True,
        readable=True,
        resolve_path=True,
        help="File path whose verified outcomes to list.",
    ),
) -> None:
    """List SQLite verified outcomes for a file (newest first)."""
    from app.persistence import _ROOT, _normalize_path, list_outcomes_for_file

    absolute_key = _normalize_path(str(path.resolve()))
    try:
        relative_key = _normalize_path(str(path.resolve().relative_to(_ROOT.resolve())))
    except ValueError:
        relative_key = absolute_key

    outcomes = list_outcomes_for_file(absolute_key)
    if not outcomes and relative_key != absolute_key:
        outcomes = list_outcomes_for_file(relative_key)

    display_key = relative_key if outcomes else absolute_key
    if not outcomes:
        console.print(f"No verified outcomes for {display_key}")
        raise typer.Exit(code=1)

    table = Table(title=f'Verified outcomes for "{display_key}"')
    table.add_column("ID", justify="right")
    table.add_column("Decision")
    table.add_column("Type", overflow="fold")
    table.add_column("Reason", overflow="fold")
    table.add_column("Review", justify="right")
    table.add_column("When", overflow="fold")

    for item in outcomes:
        table.add_row(
            str(item.id),
            "accepted" if item.accepted else "rejected",
            item.finding.finding_type,
            item.reason,
            str(item.review_id) if item.review_id is not None else "",
            item.created_at.isoformat(),
        )

    console.print(table)


@app.command("list-reviews")
def list_reviews_cmd(
    path: Path | None = typer.Argument(
        None,
        exists=True,
        readable=True,
        resolve_path=True,
        help="Optional file path filter (shows matching reviews).",
    ),
    limit: int = typer.Option(20, "--limit", "-n", help="Max reviews to show."),
) -> None:
    """List recent persisted review runs (for decide --review-id)."""
    from app.persistence import _ROOT, _normalize_path, list_reviews

    reviews = list_reviews(limit=limit)
    if path is not None:
        try:
            key = _normalize_path(str(path.resolve().relative_to(_ROOT.resolve())))
        except ValueError:
            key = _normalize_path(str(path.resolve()))
        reviews = [item for item in reviews if item.file_path == key]

    if not reviews:
        console.print("No persisted reviews found.")
        raise typer.Exit(code=1)

    table = Table(title="Persisted reviews")
    table.add_column("ID", justify="right")
    table.add_column("Worker")
    table.add_column("File", overflow="fold")
    table.add_column("Findings", justify="right")
    table.add_column("Accepted", justify="right")
    table.add_column("Needs review", justify="right")
    table.add_column("When", overflow="fold")

    for item in reviews:
        table.add_row(
            str(item.id),
            item.worker_name,
            item.file_path,
            str(len(item.review_result.findings)),
            str(item.accepted_count),
            str(item.needs_review_count),
            item.created_at.isoformat(),
        )

    console.print(table)


@app.command("audit")
def audit_cmd(
    job_id: str = typer.Argument(..., help="Submission job_id from API or CLI review."),
) -> None:
    """Show one ordered audit trail for a job_id (both workers)."""
    from app.audit import get_audit_trail

    events = get_audit_trail(job_id)
    if not events:
        console.print(f"No audit trail for job_id={job_id}")
        raise typer.Exit(code=1)

    table = Table(title=f"Audit trail — {job_id}")
    table.add_column("#", justify="right")
    table.add_column("When", overflow="fold")
    table.add_column("Worker")
    table.add_column("Stage")
    table.add_column("Detail", overflow="fold")

    for event in events:
        detail = event.detail or {}
        compact: dict[str, Any] = {}
        for key in (
            "threshold",
            "accepted_count",
            "needs_review_count",
            "finding_count",
            "ok",
            "reason",
            "review_id",
            "outcome_id",
            "accepted",
            "path",
            "workers_run",
            "persisted_review_ids",
            "storage",
        ):
            if key in detail:
                compact[key] = detail[key]
        if "prompt" in detail and isinstance(detail["prompt"], dict):
            compact["prompt_chars"] = detail["prompt"].get("total_chars")
        if "model_out" in detail and isinstance(detail["model_out"], dict):
            compact["model_out_chars"] = detail["model_out"].get("chars")
        if not compact:
            compact = detail
        table.add_row(
            str(event.id),
            event.timestamp.isoformat(),
            event.worker_name or "",
            event.stage,
            str(compact),
        )

    console.print(table)


def run() -> None:
    """Console-script entry (`secondpass`) and ``python -m app.cli`` entry."""
    # Click's Windows default expands ``*`` / ``**`` in argv against cwd before
    # Typer sees them. That breaks --include/--exclude, which are intentional
    # globs we match against root-relative paths in app.multifile.
    app(windows_expand_args=False)


if __name__ == "__main__":
    run()
