"""
autoqa/cli.py
=============
CLI entrypoint for AutoQA Agent.

Install: pip install -e .
Usage:
    autoqa run --jira https://org.atlassian.net/browse/RISK-1234 \
               --git  https://github.com/org/repo/pull/42

Environment variables (set before running):
    JIRA_BASE_URL   https://your-org.atlassian.net
    JIRA_PAT        your-jira-personal-access-token
    GITHUB_PAT      ghp_your-github-pat
"""

from __future__ import annotations

import asyncio
import json
import sys

import click

from autoqa.run import run_autoqa


@click.group()
def cli() -> None:
    """AutoQA Agent — AI-powered E2E test generation tool."""


@cli.command()
@click.option("--jira", required=True, help="Jira ticket URL or ID (e.g. RISK-1234)")
@click.option("--git",  required=True, help="GitHub PR or branch URL")
@click.option("--verbose", "-v", is_flag=True, default=False, help="Print progress")
@click.option("--json-out", is_flag=True, default=False, help="Print result as JSON")
def run(jira: str, git: str, verbose: bool, json_out: bool) -> None:
    """Run the full AutoQA pipeline on a Jira ticket + Git PR."""
    try:
        result = asyncio.run(run_autoqa(
            jira_url=jira,
            git_url=git,
            verbose=verbose,
        ))
    except Exception as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)

    if json_out:
        click.echo(result.model_dump_json(indent=2))
        return

    # Human-readable summary
    click.echo("\n── AutoQA Run Result ──────────────────────────")
    click.echo(f"Run ID:          {result.run_id}")
    click.echo(f"Phase 1 passed:  {result.phase1_passed}")

    if result.confidence_breakdown:
        bd = result.confidence_breakdown
        click.echo(f"Confidence score: {bd.composite_score} / 100 (threshold {bd.threshold})")
        click.echo(f"  Ticket quality:  {bd.ticket_quality_score}")
        click.echo(f"  Agent 2 score:   {bd.agent2_score}")
        click.echo(f"  Reconciliation:  {bd.reconciliation_score}")

    if not result.phase1_passed and result.halt_report:
        hr = result.halt_report
        click.echo("\n⚠️  HALTED — Phase 2 did not run")
        click.echo(f"Reasons: {[r.value for r in hr.halt_reasons]}")
        click.echo("\nRecommended actions:")
        for action in hr.recommended_actions:
            click.echo(f"  • {action}")
        sys.exit(2)

    if result.agent6_output:
        ag6 = result.agent6_output
        click.echo(f"\n✓ Tests written: {ag6.total_tests_written} across {len(ag6.generated_files)} file(s)")
        for f in ag6.generated_files:
            click.echo(f"  {f.file_path} ({f.test_count} tests)")

    if result.dispatch_result:
        dr = result.dispatch_result
        click.echo(f"\n✓ GitHub comment: {dr.github_comment_url or 'not dispatched'}")
        click.echo(f"✓ Jira subtasks:  {len(dr.jira_subtasks_created)} created")
        click.echo(f"✓ SOX report:     {dr.report_path or 'not generated'}")
        if dr.dispatch_errors:
            click.echo(f"⚠ Dispatch errors: {dr.dispatch_errors}")

    click.echo("───────────────────────────────────────────────\n")


@cli.command()
@click.option("--jira", required=True, help="Jira ticket URL or ID")
def validate(jira: str) -> None:
    """Run Phase 1 only (validation) — does not generate tests."""
    click.echo(f"Validating ticket: {jira}")
    click.echo("(Phase 1 only — not yet implemented as standalone command)")


# ---------------------------------------------------------------------------
# skills subcommand group
# ---------------------------------------------------------------------------

@cli.group()
def skills() -> None:
    """Manage and inspect AutoQA skills."""


@skills.command("health")
@click.option("--json-out", is_flag=True, default=False,
              help="Output as JSON instead of table")
def skills_health(json_out: bool) -> None:
    """Check health of all AutoQA skills and patterns."""
    from core.skill_registry import get_registry
    from autoqa.skill_monitor import check_skill_health, format_health_report

    registry = get_registry()
    alerts   = check_skill_health(registry=registry)

    if json_out:
        output = [
            {
                "skill_name":   a.skill_name,
                "pattern_id":   a.pattern_id,
                "state":        a.state.value,
                "message":      a.message,
                "last_seen":    a.last_seen,
                "success_rate": a.success_rate,
            }
            for a in alerts
        ]
        click.echo(json.dumps(output, indent=2))
        return

    click.echo(format_health_report(alerts))
    if any(a.state.value in ("degraded", "broken") for a in alerts):
        raise SystemExit(1)


@cli.command()
def setup() -> None:
    """Interactive first-time setup wizard (writes config/org_settings.yaml and .env)."""
    from autoqa.setup import run_setup_wizard
    run_setup_wizard()


@cli.command()
@click.option("--junit", required=True, type=click.Path(exists=True),
              help="Path to pytest JUnit XML output file")
@click.option("--run-id", default=None,
              help="Run ID to attach results to (optional)")
@click.option("--update-skills", is_flag=True, default=False,
              help="Also update pattern confidence scores in skill YAML")
def feedback(junit: str, run_id: str | None, update_skills: bool) -> None:
    """Parse test results and update run history / pattern confidence scores."""
    from pathlib import Path
    from autoqa.feedback import parse_junit_xml, update_run_history, update_pattern_confidence

    xml_path = Path(junit)
    try:
        results = parse_junit_xml(xml_path)
    except (FileNotFoundError, ValueError) as exc:
        click.echo(f"Error reading JUnit XML: {exc}", err=True)
        raise SystemExit(1)

    effective_run_id = run_id or xml_path.stem
    update_run_history(effective_run_id, results)

    total   = len(results)
    passed  = sum(1 for r in results if r["passed"])
    errors  = sum(1 for r in results if r["error"])
    click.echo(f"Processed {total} test(s): {passed} passed, {errors} error(s)")

    if update_skills:
        updated = update_pattern_confidence()
        if updated:
            click.echo(f"Updated confidence for {len(updated)} pattern(s):")
            for pid, score in sorted(updated.items()):
                click.echo(f"  {pid}: {score:.3f}")
        else:
            click.echo("No pattern confidence scores updated.")


@skills.command("version")
def skills_version() -> None:
    """Show active version for each skill."""
    from core.skill_registry import get_registry
    registry = get_registry()
    versions = registry.active_skill_versions()
    if not versions:
        click.echo("No skills registered.")
        return
    click.echo("\n  Active skill versions")
    click.echo("  " + "\u2500" * 30)
    for name, version in sorted(versions.items()):
        click.echo(f"  {name:<30} {version}")
    click.echo()


if __name__ == "__main__":
    cli()
