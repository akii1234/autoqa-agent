"""
tests/unit/test_agent2_init.py
===============================
Unit tests for agents/agent2/__init__.py — Git Repo Intelligence

Run: pytest tests/unit/test_agent2_init.py -v
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

import agents.agent2 as agent2
from agents.agent2 import _compute_halting_flags, _compute_warnings
from core.contracts import (
    Agent2Output,
    BlastRadiusEntry,
    CodeQuality,
    ComplexityEntry,
    ComponentRiskEntry,
    ComponentSignal,
    CVEFinding,
    DependencyGraph,
    HaltReason,
    ModuleRef,
    RegulatoryTag,
    SBOMDelta,
    Severity,
    VulnerabilityReport,
)


# ---------------------------------------------------------------------------
# Builders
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


def _make_vuln_report(
    critical: list[CVEFinding] | None = None,
    high: list[CVEFinding] | None = None,
    medium: list[CVEFinding] | None = None,
    not_on_allowlist: list[str] | None = None,
) -> VulnerabilityReport:
    return VulnerabilityReport(
        critical=critical or [],
        high=high or [],
        medium=medium or [],
        low=[],
        not_on_allowlist=not_on_allowlist or [],
        licence_flags=[],
        sbom_delta=SBOMDelta(added=[], removed=[], version_bumped=[]),
        transitive_chain_checked=False,
    )


def _make_code_quality(
    has_hardcoded_secret: bool = False,
    high_cc: int = 0,
    missing_docstrings: int = 0,
) -> CodeQuality:
    entries = [
        ComplexityEntry(
            module_name="mod", function_name=f"fn{i}",
            cyclomatic_complexity=12, is_priority=True
        )
        for i in range(high_cc)
    ]
    return CodeQuality(
        complexity_scores=entries,
        uncovered_paths=[],
        unsafe_patterns=[],
        missing_docstrings=[f"mod.fn{i}" for i in range(missing_docstrings)],
        missing_type_hints=[],
        dead_code_paths=[],
        has_hardcoded_secret=has_hardcoded_secret,
    )


def _make_cve(severity: Severity, cvss: float = 5.0, package: str = "pkg") -> CVEFinding:
    return CVEFinding(
        package=package,
        installed_version="1.0",
        cve_id="CVE-2023-TEST",
        cvss_score=cvss,
        severity=severity,
        fix_version=None,
    )


def _make_component_signal(score: float = 50.0) -> ComponentSignal:
    return ComponentSignal(
        priority_queue=[],
        regulatory_tagged_modules=[],
        agent2_score=score,
    )


# ---------------------------------------------------------------------------
# _compute_halting_flags
# ---------------------------------------------------------------------------

class TestComputeHaltingFlags:
    def test_no_flags_when_clean(self):
        flags = _compute_halting_flags(
            _make_dep_graph(),
            _make_vuln_report(),
            _make_code_quality(),
        )
        assert flags == []

    def test_critical_cve_triggers_flag(self):
        vuln = _make_vuln_report(
            critical=[_make_cve(Severity.CRITICAL, cvss=9.5)]
        )
        flags = _compute_halting_flags(_make_dep_graph(), vuln, _make_code_quality())
        assert HaltReason.CRITICAL_CVE in flags

    def test_critical_cve_below_threshold_no_flag(self):
        # cvss=8.9 < 9.0 threshold → no CRITICAL_CVE flag
        vuln = _make_vuln_report(
            critical=[_make_cve(Severity.CRITICAL, cvss=8.9)]
        )
        flags = _compute_halting_flags(_make_dep_graph(), vuln, _make_code_quality())
        assert HaltReason.CRITICAL_CVE not in flags

    def test_hardcoded_secret_triggers_flag(self):
        quality = _make_code_quality(has_hardcoded_secret=True)
        flags = _compute_halting_flags(_make_dep_graph(), _make_vuln_report(), quality)
        assert HaltReason.HARDCODED_SECRET in flags

    def test_circular_dep_triggers_flag(self):
        dep = _make_dep_graph(circular=True)
        flags = _compute_halting_flags(dep, _make_vuln_report(), _make_code_quality())
        assert HaltReason.CIRCULAR_DEP in flags

    def test_package_not_allowed_when_not_on_allowlist_and_has_cve(self):
        vuln = _make_vuln_report(
            high=[_make_cve(Severity.HIGH, package="newpkg")],
            not_on_allowlist=["newpkg"],
        )
        flags = _compute_halting_flags(_make_dep_graph(), vuln, _make_code_quality())
        assert HaltReason.PACKAGE_NOT_ALLOWED in flags

    def test_package_not_allowed_requires_cve(self):
        # not_on_allowlist but no CVE → warning only, no halting flag
        vuln = _make_vuln_report(not_on_allowlist=["safepkg"])
        flags = _compute_halting_flags(_make_dep_graph(), vuln, _make_code_quality())
        assert HaltReason.PACKAGE_NOT_ALLOWED not in flags

    def test_package_not_allowed_only_when_package_matches_cve(self):
        # not_on_allowlist=["otherpkg"] but CVE is for "differentpkg"
        vuln = _make_vuln_report(
            high=[_make_cve(Severity.HIGH, package="differentpkg")],
            not_on_allowlist=["otherpkg"],
        )
        flags = _compute_halting_flags(_make_dep_graph(), vuln, _make_code_quality())
        assert HaltReason.PACKAGE_NOT_ALLOWED not in flags

    def test_package_not_allowed_case_insensitive(self):
        vuln = _make_vuln_report(
            critical=[_make_cve(Severity.CRITICAL, cvss=9.5, package="MyPkg")],
            not_on_allowlist=["mypkg"],
        )
        flags = _compute_halting_flags(_make_dep_graph(), vuln, _make_code_quality())
        assert HaltReason.PACKAGE_NOT_ALLOWED in flags

    def test_package_not_allowed_checks_all_severities(self):
        # medium CVE + not_on_allowlist → still triggers
        vuln = _make_vuln_report(
            medium=[_make_cve(Severity.MEDIUM, package="badzero")],
            not_on_allowlist=["badzero"],
        )
        flags = _compute_halting_flags(_make_dep_graph(), vuln, _make_code_quality())
        assert HaltReason.PACKAGE_NOT_ALLOWED in flags

    def test_multiple_flags_all_present(self):
        vuln = _make_vuln_report(
            critical=[_make_cve(Severity.CRITICAL, cvss=9.5, package="evil")],
            not_on_allowlist=["evil"],
        )
        quality = _make_code_quality(has_hardcoded_secret=True)
        dep = _make_dep_graph(circular=True)
        flags = _compute_halting_flags(dep, vuln, quality)
        assert HaltReason.CRITICAL_CVE in flags
        assert HaltReason.HARDCODED_SECRET in flags
        assert HaltReason.CIRCULAR_DEP in flags
        assert HaltReason.PACKAGE_NOT_ALLOWED in flags


# ---------------------------------------------------------------------------
# _compute_warnings
# ---------------------------------------------------------------------------

class TestComputeWarnings:
    def test_no_warnings_when_clean(self):
        warnings = _compute_warnings(
            _make_dep_graph(), _make_vuln_report(), _make_code_quality()
        )
        assert warnings == []

    def test_not_on_allowlist_produces_warning(self):
        vuln = _make_vuln_report(not_on_allowlist=["newpkg", "otherpkg"])
        warnings = _compute_warnings(_make_dep_graph(), vuln, _make_code_quality())
        assert any("approved allowlist" in w.lower() for w in warnings)
        assert any("newpkg" in w for w in warnings)

    def test_high_cc_produces_warning(self):
        quality = _make_code_quality(high_cc=3)
        warnings = _compute_warnings(_make_dep_graph(), _make_vuln_report(), quality)
        assert any("3 function" in w for w in warnings)

    def test_missing_docstrings_produces_warning(self):
        quality = _make_code_quality(missing_docstrings=5)
        warnings = _compute_warnings(_make_dep_graph(), _make_vuln_report(), quality)
        assert any("5 changed" in w for w in warnings)

    def test_high_severity_cve_produces_warning(self):
        vuln = _make_vuln_report(high=[_make_cve(Severity.HIGH)])
        warnings = _compute_warnings(_make_dep_graph(), vuln, _make_code_quality())
        assert any("high-severity" in w.lower() for w in warnings)

    def test_all_warnings_at_once(self):
        vuln = _make_vuln_report(
            high=[_make_cve(Severity.HIGH)],
            not_on_allowlist=["mypkg"],
        )
        quality = _make_code_quality(high_cc=2, missing_docstrings=4)
        warnings = _compute_warnings(_make_dep_graph(), vuln, quality)
        assert len(warnings) == 4


# ---------------------------------------------------------------------------
# run() — integration tests
# ---------------------------------------------------------------------------

def _make_git_raw() -> dict:
    return {
        "python_files_changed": [],
        "existing_test_files": [],
        "total_files_changed": 2,
        "total_lines_changed": 50,
        "patches": [],
    }


class TestRunIntegration:
    def _mock_ss_outputs(self):
        """Return (dep_graph, vuln_report, code_quality, component_signal) mocks."""
        dep = _make_dep_graph()
        vuln = _make_vuln_report()
        quality = _make_code_quality()
        signal = _make_component_signal(score=75.0)
        return dep, vuln, quality, signal

    @pytest.mark.asyncio
    async def test_returns_agent2_output(self):
        dep, vuln, quality, signal = self._mock_ss_outputs()
        with (
            patch("agents.agent2.ss1_dependency.run", new=AsyncMock(return_value=dep)),
            patch("agents.agent2.ss2_vulnerability.run", new=AsyncMock(return_value=vuln)),
            patch("agents.agent2.ss3_quality.run", new=AsyncMock(return_value=quality)),
            patch("agents.agent2.ss4_signal.run", new=AsyncMock(return_value=signal)),
        ):
            result = await agent2.run(_make_git_raw())
        assert isinstance(result, Agent2Output)

    @pytest.mark.asyncio
    async def test_agent2_score_mirrors_component_signal(self):
        dep, vuln, quality, signal = self._mock_ss_outputs()
        with (
            patch("agents.agent2.ss1_dependency.run", new=AsyncMock(return_value=dep)),
            patch("agents.agent2.ss2_vulnerability.run", new=AsyncMock(return_value=vuln)),
            patch("agents.agent2.ss3_quality.run", new=AsyncMock(return_value=quality)),
            patch("agents.agent2.ss4_signal.run", new=AsyncMock(return_value=signal)),
        ):
            result = await agent2.run(_make_git_raw())
        assert result.agent2_score == pytest.approx(75.0)

    @pytest.mark.asyncio
    async def test_meta_fields_populated(self):
        dep, vuln, quality, signal = self._mock_ss_outputs()
        git_raw = {
            "python_files_changed": ["a.py", "b.py"],
            "existing_test_files": ["test_a.py"],
            "total_files_changed": 3,
            "total_lines_changed": 120,
            "patches": [],
        }
        with (
            patch("agents.agent2.ss1_dependency.run", new=AsyncMock(return_value=dep)),
            patch("agents.agent2.ss2_vulnerability.run", new=AsyncMock(return_value=vuln)),
            patch("agents.agent2.ss3_quality.run", new=AsyncMock(return_value=quality)),
            patch("agents.agent2.ss4_signal.run", new=AsyncMock(return_value=signal)),
        ):
            result = await agent2.run(git_raw)
        assert result.meta["files_changed"] == 3
        assert result.meta["lines_changed"] == 120
        assert result.meta["python_files_changed"] == 2
        assert result.meta["test_files_present"] is True

    @pytest.mark.asyncio
    async def test_run_id_is_string(self):
        dep, vuln, quality, signal = self._mock_ss_outputs()
        with (
            patch("agents.agent2.ss1_dependency.run", new=AsyncMock(return_value=dep)),
            patch("agents.agent2.ss2_vulnerability.run", new=AsyncMock(return_value=vuln)),
            patch("agents.agent2.ss3_quality.run", new=AsyncMock(return_value=quality)),
            patch("agents.agent2.ss4_signal.run", new=AsyncMock(return_value=signal)),
        ):
            result = await agent2.run(_make_git_raw())
        assert isinstance(result.run_id, str)
        assert len(result.run_id) > 0

    @pytest.mark.asyncio
    async def test_halting_flags_critical_cve_propagated(self):
        dep, _, quality, signal = self._mock_ss_outputs()
        vuln = _make_vuln_report(
            critical=[_make_cve(Severity.CRITICAL, cvss=9.5)]
        )
        with (
            patch("agents.agent2.ss1_dependency.run", new=AsyncMock(return_value=dep)),
            patch("agents.agent2.ss2_vulnerability.run", new=AsyncMock(return_value=vuln)),
            patch("agents.agent2.ss3_quality.run", new=AsyncMock(return_value=quality)),
            patch("agents.agent2.ss4_signal.run", new=AsyncMock(return_value=signal)),
        ):
            result = await agent2.run(_make_git_raw())
        assert HaltReason.CRITICAL_CVE in result.halting_flags

    @pytest.mark.asyncio
    async def test_halting_flags_package_not_allowed_propagated(self):
        dep, _, quality, signal = self._mock_ss_outputs()
        vuln = _make_vuln_report(
            high=[_make_cve(Severity.HIGH, package="newlib")],
            not_on_allowlist=["newlib"],
        )
        with (
            patch("agents.agent2.ss1_dependency.run", new=AsyncMock(return_value=dep)),
            patch("agents.agent2.ss2_vulnerability.run", new=AsyncMock(return_value=vuln)),
            patch("agents.agent2.ss3_quality.run", new=AsyncMock(return_value=quality)),
            patch("agents.agent2.ss4_signal.run", new=AsyncMock(return_value=signal)),
        ):
            result = await agent2.run(_make_git_raw())
        assert HaltReason.PACKAGE_NOT_ALLOWED in result.halting_flags

    @pytest.mark.asyncio
    async def test_warnings_not_on_allowlist_uses_approved_text(self):
        dep, _, quality, signal = self._mock_ss_outputs()
        vuln = _make_vuln_report(not_on_allowlist=["newpkg"])
        with (
            patch("agents.agent2.ss1_dependency.run", new=AsyncMock(return_value=dep)),
            patch("agents.agent2.ss2_vulnerability.run", new=AsyncMock(return_value=vuln)),
            patch("agents.agent2.ss3_quality.run", new=AsyncMock(return_value=quality)),
            patch("agents.agent2.ss4_signal.run", new=AsyncMock(return_value=signal)),
        ):
            result = await agent2.run(_make_git_raw())
        assert any("approved allowlist" in w.lower() for w in result.warnings)

    @pytest.mark.asyncio
    async def test_clean_run_no_flags_no_warnings(self):
        dep, vuln, quality, signal = self._mock_ss_outputs()
        with (
            patch("agents.agent2.ss1_dependency.run", new=AsyncMock(return_value=dep)),
            patch("agents.agent2.ss2_vulnerability.run", new=AsyncMock(return_value=vuln)),
            patch("agents.agent2.ss3_quality.run", new=AsyncMock(return_value=quality)),
            patch("agents.agent2.ss4_signal.run", new=AsyncMock(return_value=signal)),
        ):
            result = await agent2.run(_make_git_raw())
        assert result.halting_flags == []
        assert result.warnings == []
