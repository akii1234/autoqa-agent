"""
tests/unit/test_phase1_integration.py
=======================================
Integration tests for the full Phase 1 pipeline:
  Agent1.run() → Agent2.run() → Agent3.run() → confidence_gate.evaluate()

All agents are mocked — no real APIs called.

Run: pytest tests/unit/test_phase1_integration.py -v
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core import confidence_gate
from core.contracts import (
    AcceptanceCriterion,
    Agent2Output,
    Agent3Output,
    CodeQuality,
    ComponentSignal,
    ConfidenceScoreBreakdown,
    DependencyGraph,
    HaltReason,
    HaltReport,
    SBOMDelta,
    TicketQualityOutput,
    VulnerabilityReport,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_dep_graph(circular: bool = False) -> DependencyGraph:
    return DependencyGraph(
        nodes=[],
        edges=[],
        circular_deps=[],
        circular_dep_in_prod_path=circular,
        blast_radius_scores=[],
        sql_tables_touched=[],
        changed_modules=[],
        transitively_affected=[],
    )


def _make_vuln_report() -> VulnerabilityReport:
    return VulnerabilityReport(
        critical=[], high=[], medium=[], low=[],
        not_on_allowlist=[], licence_flags=[],
        sbom_delta=SBOMDelta(added=[], removed=[], version_bumped=[]),
        transitive_chain_checked=False,
    )


def _make_code_quality() -> CodeQuality:
    return CodeQuality(
        complexity_scores=[],
        uncovered_paths=[],
        unsafe_patterns=[],
        missing_docstrings=[],
        missing_type_hints=[],
        dead_code_paths=[],
        has_hardcoded_secret=False,
    )


def _make_agent2_output(
    score: float,
    flags: list[HaltReason] | None = None,
) -> Agent2Output:
    return Agent2Output(
        dependency_graph=_make_dep_graph(),
        vulnerability_report=_make_vuln_report(),
        code_quality=_make_code_quality(),
        component_signal=ComponentSignal(
            priority_queue=[],
            regulatory_tagged_modules=[],
            agent2_score=score,
        ),
        meta={
            "files_changed": 0,
            "lines_changed": 0,
            "python_files_changed": 0,
            "test_files_present": False,
            "run_ms": 0,
        },
        agent2_score=score,
        halting_flags=flags or [],
        warnings=[],
        run_id="test-run",
    )


def _make_ticket(
    score: float,
    gaps: list[str] | None = None,
    acs: list[AcceptanceCriterion] | None = None,
) -> TicketQualityOutput:
    return TicketQualityOutput(
        ticket_id="TEST-1",
        summary="Test ticket",
        description="A sufficiently long description " * 5,
        acceptance_criteria=acs or [],
        linked_issues=[],
        labels=[],
        ac_completeness_score=score,
        ambiguity_score=0.0,
        linked_coverage_score=score,
        context_sufficiency_score=score,
        ticket_quality_score=score,
        gaps=gaps or [],
    )


def _make_agent3(score: float) -> Agent3Output:
    return Agent3Output(
        ac_to_code_coverage={},
        code_to_ac_coverage={},
        gaps=[],
        reconciliation_score=score,
        edge_case_seeds=[],
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestPhase1Integration:
    def test_full_pass(self):
        """All scores 80, no flags → passed=True, halt_report=None."""
        ticket = _make_ticket(80)
        agent2 = _make_agent2_output(80)
        agent3 = _make_agent3(80)

        passed, breakdown, halt_report = confidence_gate.evaluate(ticket, agent2, agent3)

        assert passed is True
        assert halt_report is None
        assert isinstance(breakdown, ConfidenceScoreBreakdown)
        # composite = 80*0.35 + 80*0.30 + 80*0.35 = 80.0
        assert breakdown.composite_score == pytest.approx(80.0)

    def test_halt_low_ticket_quality(self):
        """Low ticket score → composite < 60 → passed=False."""
        ticket = _make_ticket(20)
        agent2 = _make_agent2_output(80)
        agent3 = _make_agent3(80)

        passed, breakdown, halt_report = confidence_gate.evaluate(ticket, agent2, agent3)

        assert passed is False
        assert halt_report is not None
        assert HaltReason.LOW_CONFIDENCE in halt_report.halt_reasons
        assert len(halt_report.recommended_actions) > 0

    def test_halt_critical_cve_overrides_high_scores(self):
        """Even 95/95/95 scores halt when CRITICAL_CVE flag present."""
        ticket = _make_ticket(95)
        agent2 = _make_agent2_output(95, flags=[HaltReason.CRITICAL_CVE])
        agent3 = _make_agent3(95)

        passed, breakdown, halt_report = confidence_gate.evaluate(ticket, agent2, agent3)

        assert passed is False
        assert halt_report is not None
        assert HaltReason.CRITICAL_CVE in halt_report.halt_reasons

    def test_halt_hardcoded_secret(self):
        """HARDCODED_SECRET flag halts even with high scores."""
        ticket = _make_ticket(85)
        agent2 = _make_agent2_output(85, flags=[HaltReason.HARDCODED_SECRET])
        agent3 = _make_agent3(85)

        passed, breakdown, halt_report = confidence_gate.evaluate(ticket, agent2, agent3)

        assert passed is False
        assert halt_report is not None
        assert HaltReason.HARDCODED_SECRET in halt_report.halt_reasons

    def test_exact_threshold_passes(self):
        """composite = exactly 60.0, no flags → passed=True."""
        ticket = _make_ticket(60)
        agent2 = _make_agent2_output(60)
        agent3 = _make_agent3(60)

        passed, breakdown, halt_report = confidence_gate.evaluate(ticket, agent2, agent3)

        assert passed is True
        assert halt_report is None
        assert breakdown.composite_score == pytest.approx(60.0)

    def test_one_below_threshold_fails(self):
        """composite = 59.0, no flags → passed=False."""
        ticket = _make_ticket(59)
        agent2 = _make_agent2_output(59)
        agent3 = _make_agent3(59)

        passed, breakdown, halt_report = confidence_gate.evaluate(ticket, agent2, agent3)

        assert passed is False
        assert halt_report is not None
        assert breakdown.composite_score == pytest.approx(59.0)

    def test_composite_weight_formula(self):
        """ticket=80, agent2=60, agent3=100 → 80*0.35 + 60*0.30 + 100*0.35 = 81.0"""
        ticket = _make_ticket(80)
        agent2 = _make_agent2_output(60)
        agent3 = _make_agent3(100)

        passed, breakdown, halt_report = confidence_gate.evaluate(ticket, agent2, agent3)

        # 28 + 18 + 35 = 81.0
        assert breakdown.composite_score == pytest.approx(81.0)
        assert passed is True

    def test_halt_report_has_ticket_gaps(self):
        """Low score ticket with gaps → halt_report.ticket_gaps populated."""
        ticket = _make_ticket(
            20,
            gaps=["No AC found", "Missing amount definition"],
        )
        agent2 = _make_agent2_output(20)
        agent3 = _make_agent3(20)

        passed, breakdown, halt_report = confidence_gate.evaluate(ticket, agent2, agent3)

        assert passed is False
        assert halt_report is not None
        assert "No AC found" in halt_report.ticket_gaps
        assert "Missing amount definition" in halt_report.ticket_gaps

    def test_multiple_halting_flags(self):
        """Both CRITICAL_CVE and HARDCODED_SECRET appear in halt_reasons."""
        ticket = _make_ticket(90)
        agent2 = _make_agent2_output(
            90,
            flags=[HaltReason.CRITICAL_CVE, HaltReason.HARDCODED_SECRET],
        )
        agent3 = _make_agent3(90)

        passed, breakdown, halt_report = confidence_gate.evaluate(ticket, agent2, agent3)

        assert passed is False
        assert HaltReason.CRITICAL_CVE in halt_report.halt_reasons
        assert HaltReason.HARDCODED_SECRET in halt_report.halt_reasons

    def test_breakdown_fields_populated(self):
        """ConfidenceScoreBreakdown contains all expected fields."""
        ticket = _make_ticket(70)
        agent2 = _make_agent2_output(80)
        agent3 = _make_agent3(75)

        _, breakdown, _ = confidence_gate.evaluate(ticket, agent2, agent3)

        assert breakdown.ticket_quality_score == pytest.approx(70.0)
        assert breakdown.agent2_score == pytest.approx(80.0)
        assert breakdown.reconciliation_score == pytest.approx(75.0)
        assert breakdown.threshold == pytest.approx(60.0)
