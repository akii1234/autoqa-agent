"""
agents/agent7/__init__.py
=========================
Agent 7 — Output Dispatcher

INPUT:  Agent6Output + optional HaltReport + optional run_context dict
OUTPUT: DispatchResult (core/contracts.py)

Routes final outputs to all four targets:
  1. GitHub PR comment (markdown)
  2. Jira comment + high-severity subtasks
  3. SOX HTML report (written to output/reports/)
  4. Confirm pytest files already written by Agent 6

All dispatch errors are NON-FATAL — always returns DispatchResult.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from config.settings import JIRA_BASE_URL, JIRA_PAT, GITHUB_PAT, REPORTS_DIR
from core.contracts import Agent6Output, DispatchResult, HaltReport

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Target 1 — GitHub PR comment
# ---------------------------------------------------------------------------

def _build_github_body(agent6: Agent6Output, run_context: dict[str, Any]) -> str:
    ticket_id    = run_context.get("ticket_id", "N/A")
    score        = run_context.get("confidence_score", "N/A")
    total_tests  = agent6.total_tests_written
    file_count   = len(agent6.generated_files)
    gap_count    = run_context.get("gap_count", 0)
    report_path  = run_context.get("report_path", "")
    flags        = run_context.get("halting_flags", [])

    module_rows = "\n".join(
        f"| `{f.module_under_test}` | {f.test_count} |"
        for f in agent6.generated_files
    )

    flags_section = ""
    if flags:
        flags_section = "\n### Halting flags / warnings\n" + "\n".join(f"- {fl}" for fl in flags)

    report_link = f"\n[Full SOX report]({report_path})" if report_path else ""

    return (
        f"## AutoQA Results — {ticket_id}\n"
        f"**Confidence score:** {score}/100\n"
        f"**Tests written:** {total_tests} across {file_count} files\n"
        f"**Coverage gaps:** {gap_count}\n"
        f"\n### Modules tested\n"
        f"| Module | Tests |\n"
        f"|--------|-------|\n"
        f"{module_rows}"
        f"{flags_section}"
        f"{report_link}\n"
    )


async def _dispatch_github(
    agent6:      Agent6Output,
    run_context: dict[str, Any],
    errors:      list[str],
) -> str | None:
    """POST a markdown comment to the GitHub PR. Returns comment URL or None."""
    pat = run_context.get("github_pat") or GITHUB_PAT or os.environ.get("GITHUB_PAT", "")
    if not pat:
        errors.append("GITHUB_PAT not configured")
        return None

    pr_url = run_context.get("pr_url", "")
    # Parse owner/repo/pr_number from https://github.com/{owner}/{repo}/pull/{number}
    owner = repo = pr_number = None
    parts = [p for p in pr_url.split("/") if p]
    try:
        gh_idx = parts.index("github.com")
        owner     = parts[gh_idx + 1]
        repo      = parts[gh_idx + 2]
        pr_number = parts[parts.index("pull") + 1]
    except (ValueError, IndexError):
        pass

    if not (owner and repo and pr_number):
        errors.append(f"Could not parse GitHub PR URL: {pr_url!r}")
        return None

    url  = f"https://api.github.com/repos/{owner}/{repo}/issues/{pr_number}/comments"
    body = _build_github_body(agent6, run_context)

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                url,
                json={"body": body},
                headers={
                    "Authorization": f"Bearer {pat}",
                    "Accept": "application/vnd.github+json",
                },
            )
            resp.raise_for_status()
            return resp.json().get("html_url")
    except Exception as exc:
        errors.append(f"GitHub comment failed: {exc}")
        return None


# ---------------------------------------------------------------------------
# Target 2 — Jira comment + subtasks
# ---------------------------------------------------------------------------

def _build_jira_adf_body(agent6: Agent6Output, run_context: dict[str, Any]) -> dict:
    """Build Atlassian Document Format body for Jira comment."""
    total  = agent6.total_tests_written
    files  = len(agent6.generated_files)
    score  = run_context.get("confidence_score", "N/A")
    text   = (
        f"AutoQA generated {total} test(s) across {files} file(s). "
        f"Confidence score: {score}/100."
    )
    return {
        "body": {
            "version": 1,
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": text}],
                }
            ],
        }
    }


async def _dispatch_jira(
    agent6:      Agent6Output,
    run_context: dict[str, Any],
    errors:      list[str],
) -> tuple[str | None, list[str]]:
    """POST Jira comment and create subtasks for high-severity gaps."""
    pat      = run_context.get("jira_pat") or JIRA_PAT or os.environ.get("JIRA_PAT", "")
    base_url = run_context.get("jira_base_url") or JIRA_BASE_URL or os.environ.get("JIRA_BASE_URL", "")
    ticket_id = run_context.get("ticket_id", "")

    if not pat:
        errors.append("JIRA_PAT not configured")
        return None, []

    if not base_url or not ticket_id:
        errors.append("JIRA_BASE_URL or ticket_id missing — skipping Jira dispatch")
        return None, []

    comment_id: str | None    = None
    subtasks:   list[str]     = []
    auth_header               = {"Authorization": f"Bearer {pat}", "Content-Type": "application/json"}

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            # Post comment
            comment_url = f"{base_url.rstrip('/')}/rest/api/3/issue/{ticket_id}/comment"
            resp = await client.post(comment_url, json=_build_jira_adf_body(agent6, run_context), headers=auth_header)
            resp.raise_for_status()
            comment_id = str(resp.json().get("id", ""))

            # Create subtasks for high-severity gaps
            gaps: list[dict] = run_context.get("gaps", [])
            project_key      = ticket_id.split("-")[0] if "-" in ticket_id else ticket_id
            for gap in gaps:
                if gap.get("severity") != "high":
                    continue
                desc = gap.get("description", "unknown gap")
                payload = {
                    "fields": {
                        "project":   {"key": project_key},
                        "parent":    {"key": ticket_id},
                        "summary":   f"[AutoQA] Test missing: {desc[:100]}",
                        "issuetype": {"name": "Sub-task"},
                    }
                }
                try:
                    sub_resp = await client.post(
                        f"{base_url.rstrip('/')}/rest/api/3/issue",
                        json=payload,
                        headers=auth_header,
                    )
                    sub_resp.raise_for_status()
                    subtasks.append(sub_resp.json().get("key", "unknown"))
                except Exception as sub_exc:
                    errors.append(f"Jira subtask creation failed for gap '{desc[:40]}': {sub_exc}")

    except Exception as exc:
        errors.append(f"Jira comment failed: {exc}")

    return comment_id, subtasks


# ---------------------------------------------------------------------------
# Target 3 — SOX HTML report
# ---------------------------------------------------------------------------

def _generate_html_report(
    agent6:      Agent6Output,
    run_context: dict[str, Any],
    halt_report: HaltReport | None,
) -> str:
    """Generate HTML compliance report content."""
    ticket_id = run_context.get("ticket_id", "N/A")
    run_id    = run_context.get("run_id",    "N/A")
    score     = run_context.get("confidence_score", "N/A")
    now       = datetime.utcnow().isoformat()

    file_rows = "".join(
        f"<tr><td>{f.module_under_test}</td><td>{f.test_count}</td><td>{f.file_path}</td></tr>"
        for f in agent6.generated_files
    )

    halt_section = ""
    if halt_report:
        reasons = ", ".join(r.value for r in halt_report.halt_reasons)
        halt_section = f"<h2>Halt Report</h2><p>Reasons: {reasons}</p>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><title>AutoQA SOX Report — {ticket_id}</title>
<style>body{{font-family:sans-serif;margin:2em}}table{{border-collapse:collapse;width:100%}}
th,td{{border:1px solid #ccc;padding:.4em .8em;text-align:left}}
th{{background:#eee}}</style></head>
<body>
<h1>AutoQA SOX Traceability Report</h1>
<p><strong>Run ID:</strong> {run_id} &nbsp;|&nbsp;
   <strong>Ticket:</strong> {ticket_id} &nbsp;|&nbsp;
   <strong>Generated:</strong> {now}</p>
<h2>Confidence Score</h2>
<p>{score}/100</p>
<h2>Generated Test Files</h2>
<table><tr><th>Module</th><th>Tests</th><th>File</th></tr>
{file_rows}
</table>
<h2>Summary</h2>
<p>Total tests written: {agent6.total_tests_written}</p>
{halt_section}
</body></html>
"""


async def _dispatch_report(
    agent6:      Agent6Output,
    run_context: dict[str, Any],
    halt_report: HaltReport | None,
    errors:      list[str],
) -> str | None:
    """Write SOX HTML report to output/reports/. Returns file path or None."""
    try:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        run_id    = run_context.get("run_id",    "run")
        ticket_id = run_context.get("ticket_id", "ticket")
        ts        = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        report_path = REPORTS_DIR / f"{run_id}_{ticket_id}_{ts}.html"

        html = _generate_html_report(agent6, run_context, halt_report)
        report_path.write_text(html, encoding="utf-8")
        log.info("SOX report written to %s", report_path)
        return str(report_path)
    except Exception as exc:
        errors.append(f"SOX report generation failed: {exc}")
        return None


# ---------------------------------------------------------------------------
# Target 4 — confirm pytest files
# ---------------------------------------------------------------------------

def _confirm_pytest_files(
    agent6: Agent6Output,
    errors: list[str],
) -> str:
    """Return the pytest output directory path; log any missing files."""
    paths = [f.file_path for f in agent6.generated_files]
    for p in paths:
        if not Path(p).exists():
            errors.append(f"Expected pytest file not found: {p}")

    if paths:
        return str(Path(paths[0]).parent)
    return str(REPORTS_DIR.parent.parent / "tests" / "autoqa")


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def run(
    agent6:      Agent6Output,
    halt_report: HaltReport | None = None,
    run_context: dict[str, Any] | None = None,
) -> DispatchResult:
    """Route Agent 6 outputs to all dispatch targets.

    All errors are non-fatal — always returns DispatchResult.

    Args:
        agent6:      Agent6Output from Agent 6.
        halt_report: If provided, include halt notification in dispatched outputs.
        run_context: Dict with run_id, ticket_id, pr_url, confidence_score, gaps,
                     jira_pat, jira_base_url, github_pat.

    Returns:
        DispatchResult with per-target outcomes and any non-fatal errors.
    """
    ctx    = run_context or {}
    errors: list[str] = []

    # Ensure report_path is available for the GitHub comment body
    report_path: str | None = None

    # Target 3 first so report_path can be included in GitHub comment
    report_path = await _dispatch_report(agent6, ctx, halt_report, errors)
    if report_path:
        ctx = {**ctx, "report_path": report_path}

    # Target 1
    github_url = await _dispatch_github(agent6, ctx, errors)

    # Target 2
    comment_id, subtasks = await _dispatch_jira(agent6, ctx, errors)

    # Target 4
    pytest_dir = _confirm_pytest_files(agent6, errors)

    return DispatchResult(
        github_comment_url=github_url,
        jira_comment_id=comment_id,
        jira_subtasks_created=subtasks,
        report_path=report_path,
        pytest_files_path=pytest_dir,
        dispatch_errors=errors,
    )
