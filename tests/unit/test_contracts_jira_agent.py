"""
tests/unit/test_contracts_jira_agent.py
========================================
Tests for new Jira Agent pydantic models in core/contracts.py
"""

from __future__ import annotations

import pytest

from core.contracts import (
    Requirement,
    StructuredRequirements,
    LinkedIssueContext,
    TraceabilityEntry,
    CoverageSummary,
    TraceabilityMatrix,
    TicketQualityOutput,
    AcceptanceCriterion,
)


class TestRequirement:
    def test_create_minimal(self):
        r = Requirement(
            id="REQ-001",
            text="System must validate input",
            source_field="description",
            source_ticket="PROJ-1",
            category="functional",
            linked_acs=[],
        )
        assert r.id == "REQ-001"
        assert r.category == "functional"

    def test_linked_acs_populated(self):
        r = Requirement(
            id="REQ-002",
            text="Given valid input when submitted then 200",
            source_field="acceptance_criteria",
            source_ticket="PROJ-1",
            category="functional",
            linked_acs=["Given valid input when submitted then 200"],
        )
        assert len(r.linked_acs) == 1


class TestStructuredRequirements:
    def test_create_with_requirements(self):
        req = Requirement(
            id="REQ-001",
            text="Must authenticate",
            source_field="description",
            source_ticket="PROJ-1",
            category="functional",
            linked_acs=[],
        )
        sr = StructuredRequirements(
            ticket_id="PROJ-1",
            requirements=[req],
            epic_context=None,
            dependency_requirements=[],
            total_requirements=1,
        )
        assert sr.total_requirements == 1
        assert sr.epic_context is None

    def test_with_epic_context(self):
        sr = StructuredRequirements(
            ticket_id="PROJ-1",
            requirements=[],
            epic_context="Payment processing epic",
            dependency_requirements=[],
            total_requirements=0,
        )
        assert sr.epic_context == "Payment processing epic"


class TestLinkedIssueContext:
    def test_create(self):
        lic = LinkedIssueContext(
            ticket_id="PROJ-2",
            summary="Auth service refactor",
            relationship="blocks",
            description="Refactoring the auth service",
        )
        assert lic.relationship == "blocks"


class TestTraceabilityEntry:
    def test_covered_entry(self):
        entry = TraceabilityEntry(
            requirement_id="REQ-001",
            source_ticket="PROJ-1",
            source_field="description",
            source_text="System must validate input",
            ac_text="Given invalid input when submitted then 400 returned",
            ac_testable=True,
            coverage_status="covered",
        )
        assert entry.coverage_status == "covered"
        assert entry.ac_testable is True

    def test_uncovered_entry(self):
        entry = TraceabilityEntry(
            requirement_id="REQ-002",
            source_ticket="PROJ-1",
            source_field="linked:PROJ-2",
            source_text="Depends on auth service",
            ac_text=None,
            ac_testable=False,
            coverage_status="uncovered",
        )
        assert entry.ac_text is None
        assert entry.coverage_status == "uncovered"


class TestCoverageSummary:
    def test_full_coverage(self):
        cs = CoverageSummary(
            total_requirements=3,
            covered=3,
            partial=0,
            uncovered=0,
            coverage_percent=100.0,
        )
        assert cs.coverage_percent == 100.0

    def test_partial_coverage(self):
        cs = CoverageSummary(
            total_requirements=4,
            covered=2,
            partial=1,
            uncovered=1,
            coverage_percent=50.0,
        )
        assert cs.uncovered == 1


class TestTraceabilityMatrix:
    def test_create(self):
        entry = TraceabilityEntry(
            requirement_id="REQ-001",
            source_ticket="PROJ-1",
            source_field="description",
            source_text="Must validate",
            ac_text="Given X then Y",
            ac_testable=True,
            coverage_status="covered",
        )
        summary = CoverageSummary(
            total_requirements=1, covered=1, partial=0, uncovered=0, coverage_percent=100.0
        )
        matrix = TraceabilityMatrix(
            ticket_id="PROJ-1", entries=[entry], coverage_summary=summary
        )
        assert matrix.ticket_id == "PROJ-1"
        assert len(matrix.entries) == 1


class TestTicketQualityOutputNewFields:
    def test_new_fields_default_to_none(self):
        """Existing construction pattern still works — new fields are optional."""
        tqo = TicketQualityOutput(
            ticket_id="PROJ-1",
            summary="Test",
            description="Test description",
            acceptance_criteria=[],
            linked_issues=[],
            labels=[],
            ac_completeness_score=80.0,
            ambiguity_score=10.0,
            linked_coverage_score=60.0,
            context_sufficiency_score=50.0,
            ticket_quality_score=70.0,
            gaps=[],
        )
        assert tqo.structured_requirements is None
        assert tqo.traceability_matrix is None
        assert tqo.linked_issue_context is None

    def test_new_fields_can_be_set(self):
        req = Requirement(
            id="REQ-001",
            text="Must auth",
            source_field="description",
            source_ticket="PROJ-1",
            category="functional",
            linked_acs=[],
        )
        sr = StructuredRequirements(
            ticket_id="PROJ-1",
            requirements=[req],
            epic_context=None,
            dependency_requirements=[],
            total_requirements=1,
        )
        lic = LinkedIssueContext(
            ticket_id="PROJ-2",
            summary="Blocker",
            relationship="blocks",
            description="Blocks this",
        )
        tqo = TicketQualityOutput(
            ticket_id="PROJ-1",
            summary="Test",
            description="Test description",
            acceptance_criteria=[],
            linked_issues=[],
            labels=[],
            ac_completeness_score=80.0,
            ambiguity_score=10.0,
            linked_coverage_score=60.0,
            context_sufficiency_score=50.0,
            ticket_quality_score=70.0,
            gaps=[],
            structured_requirements=sr,
            linked_issue_context=[lic],
        )
        assert tqo.structured_requirements.total_requirements == 1
        assert len(tqo.linked_issue_context) == 1
