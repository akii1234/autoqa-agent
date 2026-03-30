"""
tests/unit/test_agent3.py
==========================
Unit tests for agents/agent3/__init__.py — Reconciler

Run: pytest tests/unit/test_agent3.py -v
"""

from __future__ import annotations

import pytest

import agents.agent3 as agent3
from agents.agent3 import (
    _check_assumption_gaps,
    _check_regulatory_gaps,
    _compute_reconciliation_score,
    _extract_keywords,
    _match_ac_to_code,
    _match_module_to_ac,
)
from core.contracts import (
    AcceptanceCriterion,
    Agent2Output,
    Agent3Output,
    BlastRadiusEntry,
    CodeQuality,
    ComplexityEntry,
    ComponentRiskEntry,
    ComponentSignal,
    DependencyGraph,
    ModuleRef,
    ReconciliationGap,
    RegulatoryTag,
    SBOMDelta,
    Severity,
    UnsafePattern,
    VulnerabilityReport,
    TicketQualityOutput,
)


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def _ac(text: str, testable: bool = True) -> AcceptanceCriterion:
    return AcceptanceCriterion(text=text, is_testable=testable, ambiguity_score=0.0)


def _make_dep_graph(changed: list[str] | None = None) -> DependencyGraph:
    return DependencyGraph(
        nodes=[],
        edges=[],
        circular_deps=[],
        circular_dep_in_prod_path=False,
        blast_radius_scores=[],
        sql_tables_touched=[],
        changed_modules=changed or [],
        transitively_affected=[],
    )


def _make_vuln_report() -> VulnerabilityReport:
    return VulnerabilityReport(
        critical=[], high=[], medium=[], low=[],
        not_on_allowlist=[], licence_flags=[],
        sbom_delta=SBOMDelta(added=[], removed=[], version_bumped=[]),
        transitive_chain_checked=False,
    )


def _make_code_quality(
    complexity: list[tuple[str, str, int]] | None = None,
    unsafe: list[tuple[str, int, str, bool]] | None = None,  # (module, line, type, is_halting)
) -> CodeQuality:
    cc_entries = [
        ComplexityEntry(module_name=m, function_name=f, cyclomatic_complexity=cc, is_priority=cc > 10)
        for m, f, cc in (complexity or [])
    ]
    unsafe_entries = [
        UnsafePattern(module_name=m, line_number=ln, pattern_type=pt, bandit_code=None, is_halting=ih)
        for m, ln, pt, ih in (unsafe or [])
    ]
    return CodeQuality(
        complexity_scores=cc_entries,
        uncovered_paths=[],
        unsafe_patterns=unsafe_entries,
        missing_docstrings=[],
        missing_type_hints=[],
        dead_code_paths=[],
        has_hardcoded_secret=False,
    )


def _make_component_signal(
    tagged_modules: list[str] | None = None,
    entries: list[ComponentRiskEntry] | None = None,
) -> ComponentSignal:
    return ComponentSignal(
        priority_queue=entries or [],
        regulatory_tagged_modules=tagged_modules or [],
        agent2_score=50.0,
    )


def _make_agent2(
    changed: list[str] | None = None,
    complexity: list[tuple[str, str, int]] | None = None,
    unsafe: list[tuple[str, int, str, bool]] | None = None,
    tagged_modules: list[str] | None = None,
    signal_entries: list[ComponentRiskEntry] | None = None,
) -> Agent2Output:
    return Agent2Output(
        dependency_graph=_make_dep_graph(changed),
        vulnerability_report=_make_vuln_report(),
        code_quality=_make_code_quality(complexity, unsafe),
        component_signal=_make_component_signal(tagged_modules, signal_entries),
        meta={},
        agent2_score=50.0,
        halting_flags=[],
        warnings=[],
        run_id="test",
    )


def _make_ticket(
    acs: list[AcceptanceCriterion] | None = None,
    gaps: list[str] | None = None,
    description: str = "Some description " * 10,
) -> TicketQualityOutput:
    return TicketQualityOutput(
        ticket_id="TEST-1",
        summary="Test ticket",
        description=description,
        acceptance_criteria=acs or [],
        linked_issues=[],
        labels=[],
        ac_completeness_score=80.0,
        ambiguity_score=0.0,
        linked_coverage_score=60.0,
        context_sufficiency_score=70.0,
        ticket_quality_score=75.0,
        gaps=gaps or [],
    )


def _make_risk_entry(
    module_name: str,
    tags: list[RegulatoryTag],
) -> ComponentRiskEntry:
    return ComponentRiskEntry(
        module_name=module_name,
        risk_score=0.5,
        blast_radius_rank=0.3,
        vuln_severity_score=0.0,
        complexity_score=0.3,
        change_frequency=0.5,
        regulatory_tags=tags,
        test_priority=1,
    )


# ---------------------------------------------------------------------------
# _extract_keywords
# ---------------------------------------------------------------------------

class TestExtractKeywords:
    def test_stopwords_excluded(self):
        kws = _extract_keywords("given that when then should must will")
        assert "given" not in kws
        assert "that" not in kws
        assert "when" not in kws
        assert "then" not in kws
        assert "should" not in kws

    def test_short_words_excluded(self):
        # "pay" (3 chars) should be excluded, "payment" should be kept
        kws = _extract_keywords("pay the payment amount")
        assert "pay" not in kws
        assert "the" not in kws
        assert "payment" in kws

    def test_returns_lowercase(self):
        kws = _extract_keywords("Given PAYMENT Amount")
        assert all(w == w.lower() for w in kws)

    def test_punctuation_stripped(self):
        kws = _extract_keywords("payment, amount. validated!")
        assert "payment" in kws
        assert "amount" in kws
        assert "validated" in kws

    def test_empty_string_returns_empty(self):
        assert _extract_keywords("") == []

    def test_all_stopwords_returns_empty(self):
        assert _extract_keywords("should must will have been") == []

    def test_mixed_keeps_meaningful_words(self):
        kws = _extract_keywords("Given valid payment when submitted then receipt returned")
        assert "valid" in kws
        assert "payment" in kws
        assert "submitted" in kws
        assert "receipt" in kws
        # stopwords excluded
        assert "given" not in kws
        assert "when" not in kws
        assert "then" not in kws


# ---------------------------------------------------------------------------
# _match_ac_to_code
# ---------------------------------------------------------------------------

class TestMatchAcToCode:
    def test_keyword_match_in_module_name_returns_module(self):
        gaps: list[ReconciliationGap] = []
        result = _match_ac_to_code(
            ac_text="Given valid payment when processed then receipt returned",
            is_testable=True,
            changed_modules=["payments.processor"],
            function_names_by_module={},
            gaps=gaps,
        )
        assert result == "payments.processor"
        assert gaps == []

    def test_keyword_match_in_function_name_returns_module(self):
        gaps: list[ReconciliationGap] = []
        result = _match_ac_to_code(
            ac_text="Given valid receipt when validated then status returned",
            is_testable=True,
            changed_modules=["core.handler"],
            function_names_by_module={"core.handler": ["validate_receipt", "process"]},
            gaps=gaps,
        )
        assert result == "core.handler"
        assert gaps == []

    def test_no_keyword_match_creates_gap(self):
        gaps: list[ReconciliationGap] = []
        result = _match_ac_to_code(
            ac_text="Given valid payment when processed then receipt returned",
            is_testable=True,
            changed_modules=["utils.helpers"],
            function_names_by_module={},
            gaps=gaps,
        )
        assert result is None
        assert len(gaps) == 1
        assert gaps[0].gap_type == "ac_no_code_path"

    def test_non_testable_ac_no_match_is_medium_severity(self):
        gaps: list[ReconciliationGap] = []
        _match_ac_to_code(
            ac_text="Payment should work",
            is_testable=False,
            changed_modules=["utils.helpers"],
            function_names_by_module={},
            gaps=gaps,
        )
        assert gaps[0].severity == "medium"

    def test_testable_ac_no_match_is_high_severity(self):
        gaps: list[ReconciliationGap] = []
        _match_ac_to_code(
            ac_text="Given valid payment when submitted then 201 returned",
            is_testable=True,
            changed_modules=["utils.helpers"],
            function_names_by_module={},
            gaps=gaps,
        )
        assert gaps[0].severity == "high"

    def test_first_matching_module_returned(self):
        gaps: list[ReconciliationGap] = []
        result = _match_ac_to_code(
            ac_text="process the payment transaction",
            is_testable=True,
            changed_modules=["payments.processor", "transaction.handler"],
            function_names_by_module={},
            gaps=gaps,
        )
        # "payment" in "payments.processor" — first match wins
        assert result == "payments.processor"


# ---------------------------------------------------------------------------
# _match_module_to_ac
# ---------------------------------------------------------------------------

class TestMatchModuleToAc:
    def test_module_short_name_in_ac_text_returns_ac(self):
        gaps: list[ReconciliationGap] = []
        ac_texts = ["Given valid payment when processor runs then receipt returned"]
        ac_kws = [_extract_keywords(t) for t in ac_texts]
        result = _match_module_to_ac(
            module_name="payments.processor",
            all_ac_texts=ac_texts,
            all_ac_keywords=ac_kws,
            gaps=gaps,
        )
        assert result == ac_texts[0]
        assert gaps == []

    def test_module_short_name_not_in_any_ac_creates_gap(self):
        gaps: list[ReconciliationGap] = []
        ac_texts = ["Given valid input when submitted then output returned"]
        ac_kws = [_extract_keywords(t) for t in ac_texts]
        result = _match_module_to_ac(
            module_name="payments.processor",
            all_ac_texts=ac_texts,
            all_ac_keywords=ac_kws,
            gaps=gaps,
        )
        assert result is None
        assert len(gaps) == 1
        assert gaps[0].gap_type == "code_path_no_ac"
        assert gaps[0].severity == "medium"

    def test_gap_contains_module_name(self):
        gaps: list[ReconciliationGap] = []
        _match_module_to_ac("risk.calculator", [], [], gaps)
        assert gaps[0].module_name == "risk.calculator"

    def test_empty_ac_list_creates_gap(self):
        gaps: list[ReconciliationGap] = []
        result = _match_module_to_ac("payments.processor", [], [], gaps)
        assert result is None
        assert len(gaps) == 1


# ---------------------------------------------------------------------------
# _check_regulatory_gaps
# ---------------------------------------------------------------------------

class TestCheckRegulatoryGaps:
    def test_tagged_module_with_ac_mentioning_tag_no_gap(self):
        gaps: list[ReconciliationGap] = []
        entry = _make_risk_entry("payments.processor", [RegulatoryTag.CTR])
        agent2 = _make_agent2(
            changed=["payments.processor"],
            tagged_modules=["payments.processor"],
            signal_entries=[entry],
        )
        _check_regulatory_gaps(
            agent2,
            ["CTR threshold check for transactions over 10L"],
            gaps,
        )
        assert gaps == []

    def test_tagged_module_with_no_regulatory_ac_creates_gap(self):
        gaps: list[ReconciliationGap] = []
        entry = _make_risk_entry("payments.processor", [RegulatoryTag.CTR])
        agent2 = _make_agent2(
            changed=["payments.processor"],
            tagged_modules=["payments.processor"],
            signal_entries=[entry],
        )
        _check_regulatory_gaps(agent2, ["Payment submitted returns 201"], gaps)
        assert len(gaps) == 1
        assert gaps[0].gap_type == "regulatory_gap"
        assert gaps[0].severity == "high"

    def test_module_with_empty_tags_no_gap(self):
        gaps: list[ReconciliationGap] = []
        entry = _make_risk_entry("utils.helpers", [])
        agent2 = _make_agent2(
            changed=["utils.helpers"],
            tagged_modules=["utils.helpers"],
            signal_entries=[entry],
        )
        _check_regulatory_gaps(agent2, ["Some AC"], gaps)
        assert gaps == []

    def test_regulatory_gap_seed_contains_tag_values(self):
        gaps: list[ReconciliationGap] = []
        entry = _make_risk_entry("payments.processor", [RegulatoryTag.SOX])
        agent2 = _make_agent2(
            tagged_modules=["payments.processor"],
            signal_entries=[entry],
        )
        _check_regulatory_gaps(agent2, ["unrelated AC text"], gaps)
        assert "SOX" in gaps[0].edge_case_seed


# ---------------------------------------------------------------------------
# _check_assumption_gaps
# ---------------------------------------------------------------------------

class TestCheckAssumptionGaps:
    def test_non_halting_unsafe_pattern_creates_gap(self):
        gaps: list[ReconciliationGap] = []
        agent2 = _make_agent2(
            unsafe=[("payments.processor", 42, "bare_except", False)]
        )
        _check_assumption_gaps(agent2, gaps)
        assert len(gaps) == 1
        assert gaps[0].gap_type == "assumption_gap"
        assert gaps[0].severity == "medium"

    def test_halting_pattern_skipped(self):
        gaps: list[ReconciliationGap] = []
        agent2 = _make_agent2(
            unsafe=[("payments.processor", 10, "hardcoded_secret", True)]
        )
        _check_assumption_gaps(agent2, gaps)
        assert gaps == []

    def test_mixed_halting_and_non_halting(self):
        gaps: list[ReconciliationGap] = []
        agent2 = _make_agent2(
            unsafe=[
                ("mod.a", 5, "bare_except", False),
                ("mod.b", 10, "hardcoded_secret", True),
                ("mod.c", 15, "fstring_sql", False),
            ]
        )
        _check_assumption_gaps(agent2, gaps)
        assert len(gaps) == 2
        gap_types = {g.gap_type for g in gaps}
        assert gap_types == {"assumption_gap"}

    def test_assumption_gap_description_contains_pattern_type(self):
        gaps: list[ReconciliationGap] = []
        agent2 = _make_agent2(
            unsafe=[("risk.calc", 99, "fstring_sql", False)]
        )
        _check_assumption_gaps(agent2, gaps)
        assert "fstring_sql" in gaps[0].description
        assert "risk.calc" in gaps[0].description


# ---------------------------------------------------------------------------
# _compute_reconciliation_score
# ---------------------------------------------------------------------------

class TestComputeReconciliationScore:
    def test_all_acs_matched_no_high_gaps_returns_100(self):
        coverage = {"AC1": "mod.a", "AC2": "mod.b"}
        score = _compute_reconciliation_score(coverage, ["mod.a", "mod.b"], [])
        assert score == pytest.approx(100.0)

    def test_half_matched_no_high_gaps_returns_50(self):
        coverage = {"AC1": "mod.a", "AC2": None}
        score = _compute_reconciliation_score(coverage, ["mod.a"], [])
        assert score == pytest.approx(50.0)

    def test_zero_acs_returns_40(self):
        score = _compute_reconciliation_score({}, ["mod.a", "mod.b"], [])
        assert score == pytest.approx(40.0)

    def test_empty_changed_modules_returns_50(self):
        coverage = {"AC1": None}
        score = _compute_reconciliation_score(coverage, [], [])
        assert score == pytest.approx(50.0)

    def test_high_gap_penalty_applied(self):
        coverage = {"AC1": "mod.a"}  # 100% matched
        high_gap = ReconciliationGap(
            gap_type="regulatory_gap",
            description="gap",
            module_name="mod.a",
            ac_text=None,
            severity="high",
            edge_case_seed="seed",
        )
        score = _compute_reconciliation_score(coverage, ["mod.a"], [high_gap])
        # base=100, penalty=10 → 90
        assert score == pytest.approx(90.0)

    def test_score_floored_at_zero(self):
        # 0% matched + 11 high gaps would go to -10 → clamped to 0
        coverage = {"AC1": None}
        high_gaps = [
            ReconciliationGap(
                gap_type="ac_no_code_path", description="g",
                module_name=None, ac_text=None, severity="high", edge_case_seed="s"
            )
            for _ in range(15)
        ]
        score = _compute_reconciliation_score(coverage, ["mod.a"], high_gaps)
        assert score == 0.0

    def test_medium_gaps_not_penalised(self):
        coverage = {"AC1": "mod.a"}
        medium_gap = ReconciliationGap(
            gap_type="code_path_no_ac",
            description="gap",
            module_name="mod.b",
            ac_text=None,
            severity="medium",
            edge_case_seed="seed",
        )
        score = _compute_reconciliation_score(coverage, ["mod.a"], [medium_gap])
        assert score == pytest.approx(100.0)


# ---------------------------------------------------------------------------
# run() — integration tests
# ---------------------------------------------------------------------------

class TestRunIntegration:
    @pytest.mark.asyncio
    async def test_returns_agent3_output(self):
        ticket = _make_ticket(acs=[_ac("Given payment when submitted then receipt returned")])
        agent2 = _make_agent2(changed=["payments.processor"])
        result = await agent3.run(ticket, agent2)
        assert isinstance(result, Agent3Output)

    @pytest.mark.asyncio
    async def test_ac_to_code_coverage_has_ac_keys(self):
        acs = [
            _ac("Given valid payment when submitted then receipt returned"),
            _ac("Given invalid amount when submitted then 422 returned"),
        ]
        ticket = _make_ticket(acs=acs)
        agent2 = _make_agent2(changed=["payments.processor", "validation.handler"])
        result = await agent3.run(ticket, agent2)
        assert len(result.ac_to_code_coverage) == 2
        for ac in acs:
            assert ac.text in result.ac_to_code_coverage

    @pytest.mark.asyncio
    async def test_code_to_ac_coverage_has_module_keys(self):
        ticket = _make_ticket(acs=[_ac("Given payment when submitted then receipt returned")])
        agent2 = _make_agent2(changed=["payments.processor", "utils.helpers"])
        result = await agent3.run(ticket, agent2)
        assert len(result.code_to_ac_coverage) == 2
        assert "payments.processor" in result.code_to_ac_coverage
        assert "utils.helpers" in result.code_to_ac_coverage

    @pytest.mark.asyncio
    async def test_reconciliation_score_is_float_in_range(self):
        ticket = _make_ticket(
            acs=[_ac("Given valid payment when processed then receipt returned")]
        )
        agent2 = _make_agent2(
            changed=["payments.processor"],
            tagged_modules=[],
        )
        result = await agent3.run(ticket, agent2)
        assert isinstance(result.reconciliation_score, float)
        assert 0.0 <= result.reconciliation_score <= 100.0

    @pytest.mark.asyncio
    async def test_edge_case_seeds_non_empty_when_gaps_exist(self):
        ticket = _make_ticket()  # no ACs
        agent2 = _make_agent2(changed=["payments.processor"])
        result = await agent3.run(ticket, agent2)
        # code_path_no_ac gap created → seeds populated
        assert len(result.edge_case_seeds) > 0

    @pytest.mark.asyncio
    async def test_ticket_gaps_appended_to_edge_case_seeds(self):
        ticket = _make_ticket(
            acs=[],
            gaps=["No AC found", "Missing amount definition"],
        )
        agent2 = _make_agent2()
        result = await agent3.run(ticket, agent2)
        assert "No AC found" in result.edge_case_seeds
        assert "Missing amount definition" in result.edge_case_seeds

    @pytest.mark.asyncio
    async def test_no_duplicate_seeds(self):
        ticket = _make_ticket(
            acs=[],
            gaps=["No AC found"],
        )
        agent2 = _make_agent2()
        result = await agent3.run(ticket, agent2)
        assert result.edge_case_seeds.count("No AC found") == 1

    @pytest.mark.asyncio
    async def test_zero_acs_returns_40_score(self):
        ticket = _make_ticket(acs=[])
        agent2 = _make_agent2(changed=["payments.processor"])
        result = await agent3.run(ticket, agent2)
        assert result.reconciliation_score == pytest.approx(40.0)

    @pytest.mark.asyncio
    async def test_empty_changed_modules_returns_50_score(self):
        ticket = _make_ticket(acs=[_ac("Given payment when submitted then receipt returned")])
        agent2 = _make_agent2(changed=[])
        result = await agent3.run(ticket, agent2)
        assert result.reconciliation_score == pytest.approx(50.0)

    @pytest.mark.asyncio
    async def test_full_integration_2ac_2modules_1tag(self):
        """2 ACs, 2 modules, 1 regulatory tag — full wiring check."""
        acs = [
            _ac("Given valid payment when submitted then receipt returned"),
            _ac("Given invalid amount when submitted then validation error returned"),
        ]
        entry = _make_risk_entry(
            "payments.processor",
            [RegulatoryTag.SOX],
        )
        ticket = _make_ticket(acs=acs)
        agent2 = _make_agent2(
            changed=["payments.processor", "validation.handler"],
            tagged_modules=["payments.processor"],
            signal_entries=[entry],
        )
        result = await agent3.run(ticket, agent2)

        # Structure checks
        assert len(result.ac_to_code_coverage) == 2
        assert len(result.code_to_ac_coverage) == 2
        assert isinstance(result.reconciliation_score, float)
        assert 0.0 <= result.reconciliation_score <= 100.0
        assert isinstance(result.edge_case_seeds, list)
