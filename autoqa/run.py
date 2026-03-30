"""
autoqa/run.py
=============
Top-level orchestrator. Wires all agents and the confidence gate together.
This is what the CLI calls.

Usage (programmatic):
    from autoqa.run import run_autoqa
    result = asyncio.run(run_autoqa(
        jira_url="https://org.atlassian.net/browse/RISK-1234",
        git_url="https://github.com/org/repo/pull/42",
    ))
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime
from pathlib import Path

from config.settings import REPORTS_DIR, RUN_HISTORY_PATH
from core import confidence_gate
from core.contracts import AutoQARunResult
from core.git_fetcher import GitFetcher
from core.jira_fetcher import JiraFetcher

import agents.agent1 as agent1
import agents.agent2 as agent2
import agents.agent3 as agent3
import agents.agent4 as agent4
import agents.agent5 as agent5
import agents.agent6 as agent6
import agents.agent7 as agent7


async def run_autoqa(
    jira_url: str,
    git_url: str,
    jira_base_url: str | None = None,
    jira_pat: str | None = None,
    github_pat: str | None = None,
    verbose: bool = False,
) -> AutoQARunResult:
    """
    Full AutoQA pipeline.

    Phase 1: fetch → agent1 + agent2 (parallel) → agent3 → gate
    Phase 2: agent4 + agent5 → agent6 → agent7

    Args:
        jira_url:      Full Jira ticket URL or ticket ID (e.g. RISK-1234)
        git_url:       GitHub PR URL or branch URL
        jira_base_url: Override JIRA_BASE_URL env var
        jira_pat:      Override JIRA_PAT env var
        github_pat:    Override GITHUB_PAT env var
        verbose:       Print progress to stdout

    Returns:
        AutoQARunResult — check .phase1_passed and .halt_report
    """
    run_id = str(uuid.uuid4())[:8]
    _log(verbose, f"[{run_id}] AutoQA run started")

    # ── Phase 1: Fetch ────────────────────────────────────────────────
    _log(verbose, "  Fetching Jira ticket and Git PR...")
    jira_fetcher = JiraFetcher(base_url=jira_base_url, pat=jira_pat)
    git_fetcher  = GitFetcher(token=github_pat)

    jira_raw, git_raw = await asyncio.gather(
        jira_fetcher.fetch(jira_url),
        git_fetcher.fetch(git_url),
    )
    _log(verbose, f"  Jira: {jira_raw['ticket_id']} — {jira_raw['summary'][:60]}")
    _log(verbose, f"  Git:  {git_raw.get('total_files_changed', 0)} files changed")

    # ── Phase 1: Agent 1 + Agent 2 (parallel) ────────────────────────
    _log(verbose, "  Running Agent 1 (Jira quality) + Agent 2 (repo intelligence) in parallel...")
    ticket_quality, agent2_output = await asyncio.gather(
        agent1.run(jira_raw),
        agent2.run(git_raw),
    )
    _log(verbose, f"  Ticket quality score: {ticket_quality.ticket_quality_score}")
    _log(verbose, f"  Agent 2 score:        {agent2_output.agent2_score}")
    _log(verbose, f"  Halting flags:        {agent2_output.halting_flags or 'none'}")

    # ── Phase 1: Agent 3 (Reconciler) ────────────────────────────────
    _log(verbose, "  Running Agent 3 (reconciler)...")
    agent3_output = await agent3.run(ticket_quality, agent2_output)
    _log(verbose, f"  Reconciliation score: {agent3_output.reconciliation_score}")
    _log(verbose, f"  Gaps found:           {len(agent3_output.gaps)}")

    # ── Confidence Gate ───────────────────────────────────────────────
    _log(verbose, "  Evaluating confidence gate...")
    passed, breakdown, halt_report = confidence_gate.evaluate(
        ticket_quality, agent2_output, agent3_output
    )
    _log(verbose, f"  Composite score: {breakdown.composite_score} (threshold {breakdown.threshold})")
    _log(verbose, f"  Gate decision:   {'PASS → Phase 2' if passed else 'HALT'}")

    if not passed:
        _log(verbose, f"  Halt reasons: {[r.value for r in halt_report.halt_reasons]}")
        halt_context = {
            "run_id":           run_id,
            "ticket_id":        jira_raw.get("ticket_id", ""),
            "pr_url":           git_url,
            "confidence_score": breakdown.composite_score,
            "gap_count":        0,
            "gaps":             [],
            "halting_flags":    [r.value for r in halt_report.halt_reasons],
        }
        from core.contracts import Agent6Output
        empty_agent6 = Agent6Output(generated_files=[], conftest_path="", total_tests_written=0)
        halt_dispatch = await agent7.run(empty_agent6, halt_report=halt_report, run_context=halt_context)
        _save_run_history(run_id, jira_url, git_url, passed, breakdown.composite_score)
        return AutoQARunResult(
            run_id=run_id,
            phase1_passed=False,
            confidence_breakdown=breakdown,
            halt_report=halt_report,
            agent6_output=None,
            dispatch_result=halt_dispatch,
        )

    # ── Phase 2: Agent 4 + 5 (parallel generate + domain enrich) ─────
    _log(verbose, "  Phase 2: Generating test cases (Agent 4)...")
    agent4_output = await agent4.run(ticket_quality, agent2_output, agent3_output)
    _log(verbose, f"  Test cases generated: {agent4_output.total_generated}")

    _log(verbose, "  Injecting domain edge cases (Agent 5)...")
    agent5_output = await agent5.run(agent4_output, agent2_output)
    _log(verbose, f"  Domain edge cases added: {len(agent5_output.edge_cases)}")
    _log(verbose, f"  Total merged test cases: {len(agent5_output.merged_test_cases)}")

    # ── Phase 2: Agent 6 (Test Writer) ───────────────────────────────
    _log(verbose, "  Writing pytest files (Agent 6)...")
    agent6_output = await agent6.run(agent5_output)
    _log(verbose, f"  pytest files written: {len(agent6_output.generated_files)}")
    _log(verbose, f"  Total tests:          {agent6_output.total_tests_written}")

    # ── Phase 2: Agent 7 (Dispatch) ──────────────────────────────────
    _log(verbose, "  Dispatching outputs (Agent 7)...")
    run_context = {
        "run_id":           run_id,
        "ticket_id":        jira_raw.get("ticket_id", ""),
        "pr_url":           git_url,
        "confidence_score": breakdown.composite_score,
        "gap_count":        len(agent3_output.gaps),
        "gaps":             [g.model_dump() for g in agent3_output.gaps],
        "halting_flags":    [],
    }
    dispatch_result = await agent7.run(agent6_output, run_context=run_context)
    _log(verbose, f"  GitHub comment: {dispatch_result.github_comment_url or 'skipped'}")
    _log(verbose, f"  Jira subtasks:  {len(dispatch_result.jira_subtasks_created)}")
    _log(verbose, f"  SOX report:     {dispatch_result.report_path or 'skipped'}")

    _save_run_history(run_id, jira_url, git_url, passed, breakdown.composite_score)
    _log(verbose, f"[{run_id}] Run complete.")

    return AutoQARunResult(
        run_id=run_id,
        phase1_passed=True,
        confidence_breakdown=breakdown,
        halt_report=None,
        agent6_output=agent6_output,
        dispatch_result=dispatch_result,
    )


def _log(verbose: bool, msg: str) -> None:
    if verbose:
        print(msg)


def _save_run_history(
    run_id: str, jira_url: str, git_url: str, passed: bool, score: float
) -> None:
    """
    Append this run to run_history.json.
    Agent 2 sub-system 4 reads this for change_frequency scoring.
    """
    RUN_HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    history: list[dict] = []
    if RUN_HISTORY_PATH.exists():
        try:
            history = json.loads(RUN_HISTORY_PATH.read_text())
        except json.JSONDecodeError:
            history = []

    history.append({
        "run_id":    run_id,
        "jira_url":  jira_url,
        "git_url":   git_url,
        "passed":    passed,
        "score":     score,
        "timestamp": datetime.utcnow().isoformat(),
    })

    RUN_HISTORY_PATH.write_text(json.dumps(history, indent=2))
