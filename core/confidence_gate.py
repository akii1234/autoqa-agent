"""
core/confidence_gate.py
=======================
Confidence Gate — sits between Phase 1 and Phase 2.
Computes composite score and makes the proceed/halt decision.

Formula:
    confidence_score =
        (ticket_quality_score * 0.35)
        + (agent2_score       * 0.30)
        + (reconciliation_score * 0.35)

Threshold: >= 60 → proceed. < 60 → halt + produce HaltReport.

Also checks halting_flags from Agent 2 — any flag halts regardless of score.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from config.settings import CONFIDENCE_THRESHOLD, CONFIDENCE_WEIGHTS
from core.contracts import (
    Agent2Output,
    Agent3Output,
    ConfidenceScoreBreakdown,
    HaltReason,
    HaltReport,
    TicketQualityOutput,
)


def evaluate(
    ticket: TicketQualityOutput,
    agent2: Agent2Output,
    agent3: Agent3Output,
) -> tuple[bool, ConfidenceScoreBreakdown, HaltReport | None]:
    """
    Evaluate whether Phase 2 should proceed.

    Returns:
        (passed, breakdown, halt_report)
        If passed=True, halt_report is None.
        If passed=False, halt_report contains the full developer-facing report.
    """
    composite = _compute_composite(ticket, agent2, agent3)
    breakdown = ConfidenceScoreBreakdown(
        ticket_quality_score=ticket.ticket_quality_score,
        agent2_score=agent2.agent2_score,
        reconciliation_score=agent3.reconciliation_score,
        composite_score=composite,
        threshold=CONFIDENCE_THRESHOLD,
        passed=composite >= CONFIDENCE_THRESHOLD and not agent2.halting_flags,
    )

    if breakdown.passed:
        return True, breakdown, None

    halt_report = _build_halt_report(ticket, agent2, agent3, breakdown)
    return False, breakdown, halt_report


def _compute_composite(
    ticket: TicketQualityOutput,
    agent2: Agent2Output,
    agent3: Agent3Output,
) -> float:
    w = CONFIDENCE_WEIGHTS
    return round(
        (ticket.ticket_quality_score * w["ticket_quality"])
        + (agent2.agent2_score       * w["agent2_score"])
        + (agent3.reconciliation_score * w["reconciliation"]),
        2,
    )


def _build_halt_report(
    ticket: TicketQualityOutput,
    agent2: Agent2Output,
    agent3: Agent3Output,
    breakdown: ConfidenceScoreBreakdown,
) -> HaltReport:
    halt_reasons = list(agent2.halting_flags)
    if breakdown.composite_score < CONFIDENCE_THRESHOLD and not halt_reasons:
        halt_reasons.append(HaltReason.LOW_CONFIDENCE)

    code_issues = []
    for cve in agent2.vulnerability_report.critical:
        code_issues.append(
            f"CRITICAL CVE {cve.cve_id} in {cve.package}=={cve.installed_version} "
            f"(CVSS {cve.cvss_score})"
        )
    for pattern in agent2.code_quality.unsafe_patterns:
        if pattern.is_halting:
            code_issues.append(
                f"Hardcoded secret detected in {pattern.module_name} "
                f"line {pattern.line_number} [{pattern.bandit_code}]"
            )
    if agent2.dependency_graph.circular_dep_in_prod_path:
        code_issues.append(
            f"Circular dependency in production path: "
            f"{agent2.dependency_graph.circular_deps}"
        )

    rec_gaps = [g.description for g in agent3.gaps if g.severity == "high"]

    actions = _recommended_actions(ticket, agent2, agent3, breakdown)

    return HaltReport(
        run_id=agent2.run_id,
        confidence_breakdown=breakdown,
        halt_reasons=halt_reasons,
        ticket_gaps=ticket.gaps,
        code_issues=code_issues,
        reconciliation_gaps=rec_gaps,
        recommended_actions=actions,
    )


def _recommended_actions(
    ticket: TicketQualityOutput,
    agent2: Agent2Output,
    agent3: Agent3Output,
    breakdown: ConfidenceScoreBreakdown,
) -> list[str]:
    actions = []
    if ticket.ticket_quality_score < 50:
        actions.append(
            "Add explicit acceptance criteria to the Jira ticket. "
            "Each AC should have a measurable pass/fail condition."
        )
    if not ticket.acceptance_criteria:
        actions.append("Ticket has zero acceptance criteria — add at least 3 before re-running.")
    for cve in agent2.vulnerability_report.critical:
        actions.append(f"Upgrade {cve.package} to {cve.fix_version or 'latest patched version'} to resolve {cve.cve_id}.")
    if agent2.code_quality.has_hardcoded_secret:
        actions.append("Remove hardcoded secrets from diff and rotate affected credentials immediately.")
    if agent2.dependency_graph.circular_dep_in_prod_path:
        actions.append("Resolve circular dependency before merging — refactor to break the cycle.")
    if agent2.vulnerability_report.not_on_allowlist:
        pkgs = ", ".join(agent2.vulnerability_report.not_on_allowlist)
        actions.append(f"Request security review for new package(s): {pkgs}")
    if breakdown.reconciliation_score < 50:
        actions.append(
            "Large gap between ticket intent and implementation detected. "
            "Review Agent 3 reconciliation output and update ACs or code accordingly."
        )
    return actions
