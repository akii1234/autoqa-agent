"""
tests/unit/test_agent4.py
==========================
Unit tests for agents/agent4/__init__.py — Test Case Generator

Mock the LLM provider — no real API calls.

Run: pytest tests/unit/test_agent4.py -v
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import agents.agent4 as agent4
from agents.agent4 import (
    _Pattern,
    _generate_from_pattern,
    _infer_module_from_seed,
    _load_test_patterns,
    _generate_from_llm,
    _match_pattern,
)
from core.contracts import (
    AcceptanceCriterion,
    Agent2Output,
    Agent3Output,
    Agent4Output,
    BlastRadiusEntry,
    CodeQuality,
    ComplexityEntry,
    ComponentRiskEntry,
    ComponentSignal,
    DependencyGraph,
    RegulatoryTag,
    SBOMDelta,
    TestCase,
    TestCaseType,
    TicketQualityOutput,
    VulnerabilityReport,
)
from core.llm_provider import LLMProviderError


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def _make_pattern(
    pattern_id: str = "test_pat",
    reg_tags: list[str] | None = None,
    keywords: list[str] | None = None,
    confidence: float = 0.90,
    test_type: str = "NEGATIVE",
    parametrize_hint: str = "case_a, case_b",
    required_mocks: list[str] | None = None,
) -> _Pattern:
    data = {
        "pattern_id": pattern_id,
        "trigger": {
            "regulatory_tags": reg_tags or [],
            "function_signature_contains": keywords or [],
        },
        "confidence": {"score": confidence},
        "template": {
            "test_type": test_type.lower(),
            "description": "Test description",
            "parametrize_hint": parametrize_hint,
            "required_mocks": required_mocks or [],
        },
    }
    return _Pattern(data)


def _make_dep_graph(changed: list[str] | None = None) -> DependencyGraph:
    return DependencyGraph(
        nodes=[], edges=[], circular_deps=[],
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
    dead_code: list[str] | None = None,
) -> CodeQuality:
    return CodeQuality(
        complexity_scores=[
            ComplexityEntry(module_name=m, function_name=f,
                            cyclomatic_complexity=cc, is_priority=cc > 10)
            for m, f, cc in (complexity or [])
        ],
        uncovered_paths=[],
        unsafe_patterns=[],
        missing_docstrings=[],
        missing_type_hints=[],
        dead_code_paths=dead_code or [],
        has_hardcoded_secret=False,
    )


def _make_risk_entry(
    module_name: str,
    risk_score: float = 0.5,
    tags: list[RegulatoryTag] | None = None,
    priority: int = 1,
) -> ComponentRiskEntry:
    return ComponentRiskEntry(
        module_name=module_name,
        risk_score=risk_score,
        blast_radius_rank=0.3,
        vuln_severity_score=0.0,
        complexity_score=0.3,
        change_frequency=0.5,
        regulatory_tags=tags or [],
        test_priority=priority,
    )


def _make_agent2(
    changed: list[str] | None = None,
    complexity: list[tuple[str, str, int]] | None = None,
    dead_code: list[str] | None = None,
    entries: list[ComponentRiskEntry] | None = None,
) -> Agent2Output:
    mods = changed or []
    ents = entries or [_make_risk_entry(m, priority=i + 1) for i, m in enumerate(mods)]
    return Agent2Output(
        dependency_graph=_make_dep_graph(mods),
        vulnerability_report=_make_vuln_report(),
        code_quality=_make_code_quality(complexity, dead_code),
        component_signal=ComponentSignal(
            priority_queue=ents,
            regulatory_tagged_modules=[e.module_name for e in ents if e.regulatory_tags],
            agent2_score=60.0,
        ),
        meta={},
        agent2_score=60.0,
        halting_flags=[],
        warnings=[],
        run_id="test",
    )


def _make_agent3(
    ac_map: dict[str, str | None] | None = None,
    seeds: list[str] | None = None,
) -> Agent3Output:
    return Agent3Output(
        ac_to_code_coverage=ac_map or {},
        code_to_ac_coverage={},
        gaps=[],
        reconciliation_score=75.0,
        edge_case_seeds=seeds or [],
    )


def _make_ticket() -> TicketQualityOutput:
    return TicketQualityOutput(
        ticket_id="TEST-1",
        summary="Test",
        description="description " * 10,
        acceptance_criteria=[],
        linked_issues=[],
        labels=[],
        ac_completeness_score=80.0,
        ambiguity_score=0.0,
        linked_coverage_score=60.0,
        context_sufficiency_score=70.0,
        ticket_quality_score=75.0,
        gaps=[],
    )


def _mock_llm(response: list[dict] | None = None, error: bool = False) -> MagicMock:
    """Return a mock LLMProvider."""
    llm = MagicMock()
    if error:
        llm.complete_json = AsyncMock(
            side_effect=LLMProviderError("LLM unavailable")
        )
    else:
        llm.complete_json = AsyncMock(return_value=response or [
            {
                "function_name": "process",
                "test_type": "happy_path",
                "description": "LLM generated happy path",
                "inputs": {"x": 1},
                "expected_outcome": "Returns 200",
                "requires_mock": [],
            }
        ])
    return llm


# ---------------------------------------------------------------------------
# _match_pattern
# ---------------------------------------------------------------------------

class TestMatchPattern:
    def test_matches_when_tag_overlap_and_keyword_in_fn(self):
        pat = _make_pattern(
            reg_tags=["CTR"],
            keywords=["amount"],
            confidence=0.90,
        )
        result = _match_pattern([pat], [RegulatoryTag.CTR], "check_amount")
        assert result is pat

    def test_matches_when_trigger_tags_empty(self):
        """Empty regulatory_tags trigger matches any module."""
        pat = _make_pattern(reg_tags=[], keywords=["query"], confidence=0.90)
        result = _match_pattern([pat], [], "run_query")
        assert result is pat

    def test_no_match_when_confidence_too_low(self):
        pat = _make_pattern(reg_tags=[], keywords=["amount"], confidence=0.80)
        result = _match_pattern([pat], [], "check_amount")
        assert result is None

    def test_no_match_when_keyword_not_in_fn_name(self):
        pat = _make_pattern(reg_tags=["CTR"], keywords=["amount"], confidence=0.90)
        result = _match_pattern([pat], [RegulatoryTag.CTR], "process_payment")
        assert result is None

    def test_returns_first_match_when_multiple_qualify(self):
        pat1 = _make_pattern("p1", reg_tags=[], keywords=["process"], confidence=0.90)
        pat2 = _make_pattern("p2", reg_tags=[], keywords=["process"], confidence=0.90)
        result = _match_pattern([pat1, pat2], [], "process_order")
        assert result is pat1

    def test_no_match_when_tag_required_but_not_present(self):
        pat = _make_pattern(reg_tags=["CTR"], keywords=["amount"], confidence=0.90)
        result = _match_pattern([pat], [RegulatoryTag.SOX], "check_amount")
        assert result is None


# ---------------------------------------------------------------------------
# _generate_from_pattern
# ---------------------------------------------------------------------------

class TestGenerateFromPattern:
    def test_returns_one_case_per_hint_entry(self):
        pat = _make_pattern(parametrize_hint="case_a, case_b, case_c")
        cases = _generate_from_pattern(pat, "mod.a", "fn", None, 0.5, [])
        assert len(cases) == 3

    def test_generated_case_has_correct_pattern_id(self):
        pat = _make_pattern(pattern_id="my_pat", parametrize_hint="hint_x")
        cases = _generate_from_pattern(pat, "mod.a", "fn", None, 0.5, [])
        assert cases[0].pattern_id == "my_pat"

    def test_test_type_matches_pattern_template(self):
        pat = _make_pattern(test_type="BOUNDARY", parametrize_hint="below, above")
        cases = _generate_from_pattern(pat, "mod.a", "fn", None, 0.5, [])
        assert all(c.test_type == TestCaseType.BOUNDARY for c in cases)

    def test_required_mocks_populated_from_template(self):
        pat = _make_pattern(
            parametrize_hint="case_a",
            required_mocks=["kinesis_client", "db_session"],
        )
        cases = _generate_from_pattern(pat, "mod.a", "fn", None, 0.5, [])
        assert cases[0].requires_mock == ["kinesis_client", "db_session"]

    def test_source_ac_set_on_generated_case(self):
        pat = _make_pattern(parametrize_hint="hint_a")
        cases = _generate_from_pattern(pat, "mod.a", "fn", "Given X then Y", 0.5, [])
        assert cases[0].source_ac == "Given X then Y"


# ---------------------------------------------------------------------------
# _generate_from_llm
# ---------------------------------------------------------------------------

class TestGenerateFromLlm:
    @pytest.mark.asyncio
    async def test_sends_prompt_containing_module_and_function(self):
        llm = MagicMock()
        captured: dict = {}

        async def _mock_json(prompt, system=""):
            captured["prompt"] = prompt
            return [{"function_name": "fn", "test_type": "negative",
                     "description": "test", "inputs": {}, "expected_outcome": "ok",
                     "requires_mock": []}]

        llm.complete_json = _mock_json

        await _generate_from_llm(llm, "pay.proc", "check_amount", None, [], 0.5, [])

        assert "pay.proc" in captured["prompt"]
        assert "check_amount" in captured["prompt"]

    @pytest.mark.asyncio
    async def test_returns_test_cases_from_valid_llm_response(self):
        llm = _mock_llm([
            {"function_name": "fn", "test_type": "happy_path",
             "description": "happy test", "inputs": {"x": 1},
             "expected_outcome": "200", "requires_mock": []},
            {"function_name": "fn", "test_type": "negative",
             "description": "neg test", "inputs": {"x": -1},
             "expected_outcome": "400", "requires_mock": []},
        ])
        cases = await _generate_from_llm(
            llm, "pay.proc", "fn", None, [], 0.5, []
        )
        assert len(cases) == 2
        assert cases[0].test_type == TestCaseType.HAPPY_PATH

    @pytest.mark.asyncio
    async def test_returns_empty_list_on_llm_provider_error(self):
        llm = _mock_llm(error=True)
        cases = await _generate_from_llm(
            llm, "pay.proc", "fn", None, [], 0.5, []
        )
        assert cases == []

    @pytest.mark.asyncio
    async def test_sets_module_name_on_generated_cases(self):
        llm = _mock_llm()
        cases = await _generate_from_llm(
            llm, "pay.processor", "fn", None, [], 0.7, []
        )
        assert all(c.module_name == "pay.processor" for c in cases)


# ---------------------------------------------------------------------------
# Dead code skipping
# ---------------------------------------------------------------------------

class TestDeadCodeSkipping:
    @pytest.mark.asyncio
    async def test_dead_code_module_not_in_modules_to_test(self):
        agent2 = _make_agent2(
            changed=["pay.proc", "dead.module"],
            entries=[
                _make_risk_entry("pay.proc"),
                _make_risk_entry("dead.module"),
            ],
            dead_code=["dead.module"],
        )
        agent3 = _make_agent3()
        ticket = _make_ticket()

        with patch("agents.agent4.get_provider", return_value=_mock_llm()):
            result = await agent4.run(ticket, agent2, agent3)

        covered_and_skipped = result.modules_covered + result.modules_skipped
        assert "dead.module" not in covered_and_skipped

    @pytest.mark.asyncio
    async def test_non_dead_module_included(self):
        agent2 = _make_agent2(
            changed=["pay.proc"],
            entries=[_make_risk_entry("pay.proc")],
            complexity=[("pay.proc", "check_amount", 5)],
        )
        agent3 = _make_agent3()
        ticket = _make_ticket()

        with patch("agents.agent4.get_provider", return_value=_mock_llm()):
            result = await agent4.run(ticket, agent2, agent3)

        assert "pay.proc" in result.modules_covered or "pay.proc" in result.modules_skipped


# ---------------------------------------------------------------------------
# Edge case seeds
# ---------------------------------------------------------------------------

class TestEdgeCaseSeeds:
    @pytest.mark.asyncio
    async def test_uncovered_seed_produces_seed_test_case(self):
        agent2 = _make_agent2(changed=[])
        agent3 = _make_agent3(seeds=["Test that payment zero amount fails"])
        ticket = _make_ticket()

        with patch("agents.agent4.get_provider", return_value=_mock_llm()):
            result = await agent4.run(ticket, agent2, agent3)

        seed_cases = [tc for tc in result.test_cases if tc.source_gap]
        assert len(seed_cases) > 0
        assert any("payment zero amount" in tc.description for tc in seed_cases)

    @pytest.mark.asyncio
    async def test_seed_already_in_description_not_duplicated(self):
        """Seed text that already appears in an existing test description is skipped."""
        agent2 = _make_agent2(
            changed=["pay.proc"],
            entries=[_make_risk_entry("pay.proc")],
            complexity=[("pay.proc", "check_amount", 5)],
        )
        # LLM returns a test case whose description contains the seed
        seed = "Test payment boundary"
        llm_response = [{
            "function_name": "check_amount",
            "test_type": "boundary",
            "description": "Test payment boundary [special case]",
            "inputs": {}, "expected_outcome": "ok", "requires_mock": [],
        }]
        agent3 = _make_agent3(seeds=[seed])
        ticket = _make_ticket()

        with patch("agents.agent4.get_provider", return_value=_mock_llm(llm_response)):
            result = await agent4.run(ticket, agent2, agent3)

        # seed text appears in existing description → should NOT be added again
        seed_cases = [tc for tc in result.test_cases
                      if tc.source_gap == seed]
        assert len(seed_cases) == 0


# ---------------------------------------------------------------------------
# run() integration
# ---------------------------------------------------------------------------

class TestRunIntegration:
    @pytest.mark.asyncio
    async def test_empty_priority_queue_returns_zero_cases(self):
        agent2 = _make_agent2(changed=[], entries=[])
        agent3 = _make_agent3()
        ticket = _make_ticket()

        with patch("agents.agent4.get_provider", return_value=_mock_llm()):
            result = await agent4.run(ticket, agent2, agent3)

        assert result.total_generated == 0
        assert isinstance(result, Agent4Output)

    @pytest.mark.asyncio
    async def test_module_with_pattern_match_no_llm_called(self):
        """When pattern matches, LLM should not be called."""
        entry = _make_risk_entry("auth.handler", tags=[RegulatoryTag.ACCESS_CONTROL])
        agent2 = _make_agent2(
            changed=["auth.handler"],
            entries=[entry],
            complexity=[("auth.handler", "validate_token", 5)],
        )
        agent3 = _make_agent3()
        ticket = _make_ticket()

        mock_llm = _mock_llm()
        with patch("agents.agent4.get_provider", return_value=mock_llm):
            result = await agent4.run(ticket, agent2, agent3)

        # Pattern for auth_token_validation should match → LLM not called
        mock_llm.complete_json.assert_not_called()
        assert result.total_generated > 0
        assert any(tc.pattern_id == "auth_token_validation" for tc in result.test_cases)

    @pytest.mark.asyncio
    async def test_module_without_pattern_match_calls_llm(self):
        entry = _make_risk_entry("risk.calculator")
        agent2 = _make_agent2(
            changed=["risk.calculator"],
            entries=[entry],
            complexity=[("risk.calculator", "compute_score", 5)],
        )
        agent3 = _make_agent3()
        ticket = _make_ticket()

        mock_llm = _mock_llm()
        with patch("agents.agent4.get_provider", return_value=mock_llm):
            result = await agent4.run(ticket, agent2, agent3)

        mock_llm.complete_json.assert_called_once()
        assert result.total_generated >= 1

    @pytest.mark.asyncio
    async def test_llm_failure_puts_module_in_skipped(self):
        entry = _make_risk_entry("risk.calculator")
        agent2 = _make_agent2(
            changed=["risk.calculator"],
            entries=[entry],
            complexity=[("risk.calculator", "compute_score", 5)],
        )
        agent3 = _make_agent3()
        ticket = _make_ticket()

        failing_llm = _mock_llm(error=True)
        with patch("agents.agent4.get_provider", return_value=failing_llm):
            result = await agent4.run(ticket, agent2, agent3)

        assert "risk.calculator" in result.modules_skipped
        assert "risk.calculator" not in result.modules_covered

    @pytest.mark.asyncio
    async def test_llm_failure_for_one_module_others_still_processed(self):
        entries = [
            _make_risk_entry("pay.proc", priority=1),
            _make_risk_entry("risk.calc", priority=2),
        ]
        agent2 = _make_agent2(
            changed=["pay.proc", "risk.calc"],
            entries=entries,
            complexity=[
                ("pay.proc", "process_payment", 5),
                ("risk.calc", "compute_score", 5),
            ],
        )
        agent3 = _make_agent3()
        ticket = _make_ticket()

        call_count = 0

        async def _failing_on_second(prompt, system=""):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise LLMProviderError("LLM down")
            return [{"function_name": "f", "test_type": "happy_path",
                     "description": "test", "inputs": {},
                     "expected_outcome": "ok", "requires_mock": []}]

        mock_llm = MagicMock()
        mock_llm.complete_json = _failing_on_second

        with patch("agents.agent4.get_provider", return_value=mock_llm):
            result = await agent4.run(ticket, agent2, agent3)

        # First module should succeed, second fails
        assert len(result.modules_covered) >= 1
        assert len(result.modules_skipped) >= 1
