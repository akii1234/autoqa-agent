"""
tests/unit/test_agent5.py
==========================
Unit tests for agents/agent5/__init__.py — Domain Edge Case Engine

Run: pytest tests/unit/test_agent5.py -v
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch
from core.skill_registry import SkillRegistry

import pytest
import yaml

import agents.agent5 as agent5
from core.contracts import (
    Agent2Output,
    Agent4Output,
    Agent5Output,
    CodeQuality,
    ComponentRiskEntry,
    ComponentSignal,
    DependencyGraph,
    RegulatoryTag,
    SBOMDelta,
    TestCase,
    TestCaseType,
    VulnerabilityReport,
)


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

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


def _make_code_quality() -> CodeQuality:
    return CodeQuality(
        complexity_scores=[], uncovered_paths=[], unsafe_patterns=[],
        missing_docstrings=[], missing_type_hints=[],
        dead_code_paths=[], has_hardcoded_secret=False,
    )


def _make_risk_entry(
    module_name: str,
    tags: list[RegulatoryTag],
    priority: int = 1,
) -> ComponentRiskEntry:
    return ComponentRiskEntry(
        module_name=module_name,
        risk_score=0.5,
        blast_radius_rank=0.3,
        vuln_severity_score=0.0,
        complexity_score=0.3,
        change_frequency=0.5,
        regulatory_tags=tags,
        test_priority=priority,
    )


def _make_agent2(
    tagged_modules: list[str] | None = None,
    entries: list[ComponentRiskEntry] | None = None,
) -> Agent2Output:
    return Agent2Output(
        dependency_graph=_make_dep_graph(),
        vulnerability_report=_make_vuln_report(),
        code_quality=_make_code_quality(),
        component_signal=ComponentSignal(
            priority_queue=entries or [],
            regulatory_tagged_modules=tagged_modules or [],
            agent2_score=60.0,
        ),
        meta={},
        agent2_score=60.0,
        halting_flags=[],
        warnings=[],
        run_id="test",
    )


def _make_agent4(test_cases: list[TestCase] | None = None) -> Agent4Output:
    tcs = test_cases or []
    return Agent4Output(
        test_cases=tcs,
        total_generated=len(tcs),
        modules_covered=[],
        modules_skipped=[],
    )


def _make_test_case(
    test_id: str = "tc1",
    source_gap: str | None = None,
) -> TestCase:
    return TestCase(
        test_id=test_id,
        module_name="pay.proc",
        function_name="process",
        test_type=TestCaseType.HAPPY_PATH,
        description="Happy path test",
        preconditions=[],
        inputs={},
        expected_outcome="200",
        source_ac=None,
        source_gap=source_gap,
        risk_score=0.5,
        requires_mock=[],
    )


def _write_skill_files(tmp_path: Path, core_rules=None, org_rules=None):
    """Write temporary skill files and return (skill_registry_path, skills_dir)."""
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()

    if core_rules is not None:
        core_path = skills_dir / "regulatory_tags_core_v1.yaml"
        core_path.write_text(yaml.dump({"rules": core_rules}))

    if org_rules is not None:
        org_path = skills_dir / "regulatory_tags_org_v1.yaml"
        org_path.write_text(yaml.dump({"rules": org_rules}))

    registry = {
        "active_skills": {
            "regulatory_tags_core": {"version": "v1"},
            "regulatory_tags_org": {"version": "v1"},
        }
    }
    reg_path = tmp_path / "skill_registry.yaml"
    reg_path.write_text(yaml.dump(registry))

    return reg_path, skills_dir


# ---------------------------------------------------------------------------
# Domain pack loading
# ---------------------------------------------------------------------------

class TestDomainPackLoading:
    @pytest.mark.asyncio
    async def test_loads_rules_from_both_core_and_org(self, tmp_path):
        core_rules = [{
            "pattern": "*auth*",
            "tags": ["ACCESS_CONTROL"],
            "edge_cases": [{"description": "Expired token", "inputs": {}, "expected": "401", "rule_ref": "AUTH_EXP"}],
        }]
        org_rules = [{
            "pattern": "*transaction*",
            "tags": ["CTR"],
            "edge_cases": [{"description": "CTR threshold", "inputs": {}, "expected": "CTR flagged", "rule_ref": "CTR_10L"}],
        }]
        reg_path, skills_dir = _write_skill_files(tmp_path, core_rules, org_rules)

        entry = _make_risk_entry("payments.transaction", [RegulatoryTag.CTR, RegulatoryTag.ACCESS_CONTROL])
        a2 = _make_agent2(
            tagged_modules=["payments.transaction"],
            entries=[entry],
        )
        a4 = _make_agent4()

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        # Should have injected cases from both core and org
        assert len(result.edge_cases) >= 2

    @pytest.mark.asyncio
    async def test_missing_core_file_org_still_loaded(self, tmp_path):
        org_rules = [{
            "pattern": "*payment*",
            "tags": ["CTR"],
            "edge_cases": [{"description": "CTR test", "inputs": {}, "expected": "ok", "rule_ref": "CTR_R1"}],
        }]
        # Only write org, not core
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        (skills_dir / "regulatory_tags_org_v1.yaml").write_text(yaml.dump({"rules": org_rules}))
        registry = {
            "active_skills": {
                "regulatory_tags_core": {"version": "v1"},
                "regulatory_tags_org": {"version": "v1"},
            }
        }
        reg_path = tmp_path / "skill_registry.yaml"
        reg_path.write_text(yaml.dump(registry))

        entry = _make_risk_entry("payments.processor", [RegulatoryTag.CTR])
        a2 = _make_agent2(tagged_modules=["payments.processor"], entries=[entry])
        a4 = _make_agent4()

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        # Org rules should still produce cases
        assert len(result.edge_cases) >= 1

    @pytest.mark.asyncio
    async def test_missing_org_file_core_still_loaded(self, tmp_path):
        core_rules = [{
            "pattern": "*auth*",
            "tags": ["ACCESS_CONTROL"],
            "edge_cases": [{"description": "Expired token", "inputs": {}, "expected": "401", "rule_ref": "AUTH_E"}],
        }]
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        (skills_dir / "regulatory_tags_core_v1.yaml").write_text(yaml.dump({"rules": core_rules}))
        registry = {
            "active_skills": {
                "regulatory_tags_core": {"version": "v1"},
                "regulatory_tags_org": {"version": "v1"},
            }
        }
        reg_path = tmp_path / "skill_registry.yaml"
        reg_path.write_text(yaml.dump(registry))

        entry = _make_risk_entry("auth.handler", [RegulatoryTag.ACCESS_CONTROL])
        a2 = _make_agent2(tagged_modules=["auth.handler"], entries=[entry])
        a4 = _make_agent4()

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        assert len(result.edge_cases) >= 1

    @pytest.mark.asyncio
    async def test_both_missing_returns_empty_with_agent4_cases(self, tmp_path):
        reg_path = tmp_path / "skill_registry.yaml"
        reg_path.write_text(yaml.dump({"active_skills": {}}))
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()

        a2 = _make_agent2(tagged_modules=["pay.proc"])
        tc = _make_test_case("original")
        a4 = _make_agent4([tc])

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        assert result.edge_cases == []
        assert result.tags_triggered == []
        assert result.merged_test_cases == [tc]


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

class TestMatching:
    def _ctr_rules(self):
        return [{
            "pattern": "*transaction*",
            "tags": ["CTR", "AML"],
            "edge_cases": [
                {"description": "CTR at threshold", "inputs": {"amount": 1000000}, "expected": "CTR flagged", "rule_ref": "CTR_THRESHOLD"},
                {"description": "CTR below threshold", "inputs": {"amount": 999999}, "expected": "no CTR", "rule_ref": "CTR_BELOW"},
            ],
        }]

    @pytest.mark.asyncio
    async def test_module_with_ctr_tag_injects_ctr_rules(self, tmp_path):
        reg_path, skills_dir = _write_skill_files(tmp_path, core_rules=self._ctr_rules(), org_rules=[])

        entry = _make_risk_entry("payments.transaction", [RegulatoryTag.CTR])
        a2 = _make_agent2(tagged_modules=["payments.transaction"], entries=[entry])
        a4 = _make_agent4()

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        assert len(result.edge_cases) == 2
        assert RegulatoryTag.CTR in result.tags_triggered

    @pytest.mark.asyncio
    async def test_module_with_unmatched_tag_no_domain_cases(self, tmp_path):
        # Rule only has CTR tag, module has SOX tag
        reg_path, skills_dir = _write_skill_files(tmp_path, core_rules=self._ctr_rules(), org_rules=[])

        entry = _make_risk_entry("risk.model", [RegulatoryTag.SOX])
        a2 = _make_agent2(tagged_modules=["risk.model"], entries=[entry])
        a4 = _make_agent4()

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        assert result.edge_cases == []

    @pytest.mark.asyncio
    async def test_multiple_tags_on_one_module_all_rules_injected(self, tmp_path):
        core_rules = [
            {
                "pattern": "*auth*",
                "tags": ["ACCESS_CONTROL"],
                "edge_cases": [{"description": "auth test", "inputs": {}, "expected": "401", "rule_ref": "AUTH_R1"}],
            },
            {
                "pattern": "*report*",
                "tags": ["SOX"],
                "edge_cases": [{"description": "sox test", "inputs": {}, "expected": "ok", "rule_ref": "SOX_R1"}],
            },
        ]
        reg_path, skills_dir = _write_skill_files(tmp_path, core_rules=core_rules, org_rules=[])

        entry = _make_risk_entry("auth.report", [RegulatoryTag.ACCESS_CONTROL, RegulatoryTag.SOX])
        a2 = _make_agent2(tagged_modules=["auth.report"], entries=[entry])
        a4 = _make_agent4()

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        assert len(result.edge_cases) == 2
        assert RegulatoryTag.ACCESS_CONTROL in result.tags_triggered
        assert RegulatoryTag.SOX in result.tags_triggered


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------

class TestDeduplication:
    @pytest.mark.asyncio
    async def test_rule_ref_already_in_agent4_source_gap_not_added(self, tmp_path):
        core_rules = [{
            "pattern": "*payment*",
            "tags": ["CTR"],
            "edge_cases": [
                {"description": "CTR test", "inputs": {}, "expected": "ok", "rule_ref": "CTR_DUP"},
            ],
        }]
        reg_path, skills_dir = _write_skill_files(tmp_path, core_rules=core_rules, org_rules=[])

        # Agent 4 already has a case with matching source_gap
        existing = _make_test_case("existing", source_gap="domain_rule:CTR_DUP")
        entry = _make_risk_entry("payments.proc", [RegulatoryTag.CTR])
        a2 = _make_agent2(tagged_modules=["payments.proc"], entries=[entry])
        a4 = _make_agent4([existing])

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        assert result.edge_cases == []

    @pytest.mark.asyncio
    async def test_new_rule_ref_is_added(self, tmp_path):
        core_rules = [{
            "pattern": "*payment*",
            "tags": ["CTR"],
            "edge_cases": [
                {"description": "CTR new test", "inputs": {}, "expected": "ok", "rule_ref": "CTR_NEW"},
            ],
        }]
        reg_path, skills_dir = _write_skill_files(tmp_path, core_rules=core_rules, org_rules=[])

        entry = _make_risk_entry("payments.proc", [RegulatoryTag.CTR])
        a2 = _make_agent2(tagged_modules=["payments.proc"], entries=[entry])
        a4 = _make_agent4()

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        assert len(result.edge_cases) == 1


# ---------------------------------------------------------------------------
# Merge order
# ---------------------------------------------------------------------------

class TestMergeOrder:
    @pytest.mark.asyncio
    async def test_agent4_cases_appear_before_domain_cases(self, tmp_path):
        core_rules = [{
            "pattern": "*transaction*",
            "tags": ["CTR"],
            "edge_cases": [
                {"description": "CTR domain", "inputs": {}, "expected": "ok", "rule_ref": "CTR_M1"},
            ],
        }]
        reg_path, skills_dir = _write_skill_files(tmp_path, core_rules=core_rules, org_rules=[])

        agent4_tc = _make_test_case("agent4_tc")
        entry = _make_risk_entry("pay.transaction", [RegulatoryTag.CTR])
        a2 = _make_agent2(tagged_modules=["pay.transaction"], entries=[entry])
        a4 = _make_agent4([agent4_tc])

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        assert result.merged_test_cases[0].test_id == "agent4_tc"
        # Domain case should come after
        assert result.merged_test_cases[-1].test_type == TestCaseType.REGULATORY


# ---------------------------------------------------------------------------
# Output shape
# ---------------------------------------------------------------------------

class TestOutput:
    @pytest.mark.asyncio
    async def test_tags_triggered_contains_only_matched_tags(self, tmp_path):
        core_rules = [{
            "pattern": "*auth*",
            "tags": ["ACCESS_CONTROL"],
            "edge_cases": [
                {"description": "auth test", "inputs": {}, "expected": "401", "rule_ref": "AUTH_OUT"},
            ],
        }]
        reg_path, skills_dir = _write_skill_files(tmp_path, core_rules=core_rules, org_rules=[])

        entry = _make_risk_entry("auth.handler", [RegulatoryTag.ACCESS_CONTROL, RegulatoryTag.CTR])
        a2 = _make_agent2(tagged_modules=["auth.handler"], entries=[entry])
        a4 = _make_agent4()

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        # Only ACCESS_CONTROL matched rules → CTR not in tags_triggered
        assert RegulatoryTag.ACCESS_CONTROL in result.tags_triggered
        assert RegulatoryTag.CTR not in result.tags_triggered

    @pytest.mark.asyncio
    async def test_merged_equals_agent4_plus_domain(self, tmp_path):
        core_rules = [{
            "pattern": "*payment*",
            "tags": ["CTR"],
            "edge_cases": [
                {"description": "CTR check", "inputs": {}, "expected": "ok", "rule_ref": "CTR_EQ"},
            ],
        }]
        reg_path, skills_dir = _write_skill_files(tmp_path, core_rules=core_rules, org_rules=[])

        agent4_tc = _make_test_case("agent4_only")
        entry = _make_risk_entry("payments.proc", [RegulatoryTag.CTR])
        a2 = _make_agent2(tagged_modules=["payments.proc"], entries=[entry])
        a4 = _make_agent4([agent4_tc])

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        assert len(result.merged_test_cases) == len(a4.test_cases) + len(result.edge_cases)


# ---------------------------------------------------------------------------
# run() integration
# ---------------------------------------------------------------------------

class TestRunIntegration:
    @pytest.mark.asyncio
    async def test_empty_regulatory_tagged_modules_merged_unchanged(self, tmp_path):
        reg_path, skills_dir = _write_skill_files(tmp_path, core_rules=[], org_rules=[])
        agent4_tc = _make_test_case("tc_untouched")
        a2 = _make_agent2(tagged_modules=[])
        a4 = _make_agent4([agent4_tc])

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        assert result.merged_test_cases == [agent4_tc]
        assert result.edge_cases == []

    @pytest.mark.asyncio
    async def test_tagged_modules_with_matching_rules_appended(self, tmp_path):
        core_rules = [{
            "pattern": "*risk*",
            "tags": ["SOX"],
            "edge_cases": [
                {"description": "SOX boundary", "inputs": {}, "expected": "ok", "rule_ref": "SOX_B1"},
            ],
        }]
        reg_path, skills_dir = _write_skill_files(tmp_path, core_rules=core_rules, org_rules=[])

        entry = _make_risk_entry("risk.engine", [RegulatoryTag.SOX])
        a2 = _make_agent2(tagged_modules=["risk.engine"], entries=[entry])
        a4 = _make_agent4()

        with patch("agents.agent5.get_registry", return_value=SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)):
            result = await agent5.run(a4, a2)

        assert len(result.merged_test_cases) == 1
        assert result.merged_test_cases[0].test_type == TestCaseType.REGULATORY
        assert RegulatoryTag.SOX in result.tags_triggered
