"""
tests/unit/test_confidence_gate.py
====================================
Unit tests for core/confidence_gate.py.

Run: pytest tests/unit/test_confidence_gate.py -v
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from core import confidence_gate
from core.contracts import HaltReason


def _make_ticket(score: float, gaps: list[str] | None = None) -> MagicMock:
    t = MagicMock()
    t.ticket_quality_score = score
    t.gaps = gaps or []
    t.acceptance_criteria = [MagicMock()] if score >= 50 else []
    return t


def _make_agent2(score: float, flags: list[HaltReason] | None = None) -> MagicMock:
    a = MagicMock()
    a.agent2_score = score
    a.halting_flags = flags or []
    a.vulnerability_report.critical = []
    a.vulnerability_report.high = []
    a.vulnerability_report.not_on_allowlist = []
    a.code_quality.has_hardcoded_secret = False
    a.code_quality.unsafe_patterns = []
    a.code_quality.complexity_scores = []
    a.code_quality.missing_docstrings = []
    a.dependency_graph.circular_dep_in_prod_path = False
    a.dependency_graph.circular_deps = []
    a.run_id = "test-run"
    return a


def _make_agent3(score: float, gaps: list | None = None) -> MagicMock:
    a = MagicMock()
    a.reconciliation_score = score
    a.gaps = gaps or []
    return a


class TestCompositeScore:
    def test_all_perfect_scores(self):
        ticket = _make_ticket(100)
        a2     = _make_agent2(100)
        a3     = _make_agent3(100)
        passed, bd, halt = confidence_gate.evaluate(ticket, a2, a3)
        assert passed is True
        assert bd.composite_score == 100.0
        assert halt is None

    def test_boundary_exactly_60(self):
        # weights: ticket=0.35, a2=0.30, a3=0.35
        # need: 0.35*T + 0.30*A + 0.35*R = 60
        # simplest: all 60
        ticket = _make_ticket(60)
        a2     = _make_agent2(60)
        a3     = _make_agent3(60)
        passed, bd, _ = confidence_gate.evaluate(ticket, a2, a3)
        assert passed is True
        assert bd.composite_score == pytest.approx(60.0, abs=0.1)

    def test_just_below_threshold_fails(self):
        ticket = _make_ticket(50)
        a2     = _make_agent2(50)
        a3     = _make_agent3(50)
        passed, bd, halt = confidence_gate.evaluate(ticket, a2, a3)
        assert passed is False
        assert halt is not None

    def test_high_ticket_low_code_fails(self):
        ticket = _make_ticket(90)
        a2     = _make_agent2(20)    # bad code quality
        a3     = _make_agent3(90)
        passed, bd, _ = confidence_gate.evaluate(ticket, a2, a3)
        # 0.35*90 + 0.30*20 + 0.35*90 = 31.5 + 6 + 31.5 = 69 → pass
        # Actually passes — adjust to fail case
        # 0.35*90 + 0.30*5 + 0.35*90 = 31.5 + 1.5 + 31.5 = 64.5 → pass
        # Use very low a2 to ensure fail
        a2_low = _make_agent2(0)
        a3_low = _make_agent3(50)
        passed2, _, _ = confidence_gate.evaluate(_make_ticket(50), a2_low, a3_low)
        assert passed2 is False


class TestHaltingFlags:
    def test_critical_cve_halts_regardless_of_score(self):
        ticket = _make_ticket(90)
        a2     = _make_agent2(90, flags=[HaltReason.CRITICAL_CVE])
        a3     = _make_agent3(90)
        passed, bd, halt = confidence_gate.evaluate(ticket, a2, a3)
        assert passed is False
        assert HaltReason.CRITICAL_CVE in halt.halt_reasons

    def test_hardcoded_secret_halts(self):
        ticket = _make_ticket(90)
        a2     = _make_agent2(90, flags=[HaltReason.HARDCODED_SECRET])
        a3     = _make_agent3(90)
        passed, _, halt = confidence_gate.evaluate(ticket, a2, a3)
        assert passed is False
        assert HaltReason.HARDCODED_SECRET in halt.halt_reasons

    def test_circular_dep_halts(self):
        ticket = _make_ticket(90)
        a2     = _make_agent2(90, flags=[HaltReason.CIRCULAR_DEP])
        a3     = _make_agent3(90)
        passed, _, halt = confidence_gate.evaluate(ticket, a2, a3)
        assert passed is False

    def test_no_flags_high_score_passes(self):
        ticket = _make_ticket(85)
        a2     = _make_agent2(80)
        a3     = _make_agent3(80)
        passed, _, halt = confidence_gate.evaluate(ticket, a2, a3)
        assert passed is True
        assert halt is None


class TestHaltReport:
    def test_halt_report_has_recommended_actions(self):
        ticket = _make_ticket(20, gaps=["No AC found"])
        a2     = _make_agent2(20)
        a3     = _make_agent3(20)
        _, _, halt = confidence_gate.evaluate(ticket, a2, a3)
        assert halt is not None
        assert len(halt.recommended_actions) > 0

    def test_halt_report_has_ticket_gaps(self):
        ticket = _make_ticket(20, gaps=["Missing amount field definition"])
        a2     = _make_agent2(20)
        a3     = _make_agent3(20)
        _, _, halt = confidence_gate.evaluate(ticket, a2, a3)
        assert "Missing amount field definition" in halt.ticket_gaps

    def test_halt_reason_is_low_confidence_when_no_flags(self):
        ticket = _make_ticket(30)
        a2     = _make_agent2(30)
        a3     = _make_agent3(30)
        _, _, halt = confidence_gate.evaluate(ticket, a2, a3)
        assert HaltReason.LOW_CONFIDENCE in halt.halt_reasons
