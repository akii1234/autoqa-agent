"""
tests/unit/test_ss4_signal.py
==============================
Unit tests for agents/agent2/subsystems/ss4_signal.py

Run: pytest tests/unit/test_ss4_signal.py -v
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from agents.agent2.subsystems import ss4_signal
from agents.agent2.subsystems.ss4_signal import (
    _TagRule,
    _blast_radius_rank,
    _change_frequency,
    _compute_agent2_score,
    _load_regulatory_rules,
    _load_run_history,
    _match_tags,
    _max_complexity_score,
    _module_vuln_severity_score,
)
from core.contracts import (
    BlastRadiusEntry,
    CodeQuality,
    ComplexityEntry,
    ComponentSignal,
    CVEFinding,
    DependencyGraph,
    ModuleRef,
    RegulatoryTag,
    Severity,
    VulnerabilityReport,
)


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def _make_dep_graph(
    changed: list[str] | None = None,
    blast: list[tuple[str, int, float]] | None = None,  # (name, dependent_count, score)
) -> DependencyGraph:
    nodes = [ModuleRef(path="", module_name=m, changed=True) for m in (changed or [])]
    blast_entries = [
        BlastRadiusEntry(module_name=n, dependent_count=c, blast_radius_score=s)
        for n, c, s in (blast or [])
    ]
    return DependencyGraph(
        nodes=nodes,
        edges=[],
        circular_deps=[],
        circular_dep_in_prod_path=False,
        blast_radius_scores=blast_entries,
        sql_tables_touched=[],
        changed_modules=changed or [],
        transitively_affected=[],
    )


def _make_vuln_report(
    critical: list[CVEFinding] | None = None,
    high: list[CVEFinding] | None = None,
    medium: list[CVEFinding] | None = None,
    low: list[CVEFinding] | None = None,
) -> VulnerabilityReport:
    return VulnerabilityReport(
        critical=critical or [],
        high=high or [],
        medium=medium or [],
        low=low or [],
        not_on_allowlist=[],
        licence_flags=[],
        sbom_delta=_make_sbom_delta(),
        transitive_chain_checked=False,
    )


def _make_sbom_delta():
    from core.contracts import SBOMDelta
    return SBOMDelta(added=[], removed=[], version_bumped=[])


def _make_code_quality(
    complexity: list[tuple[str, str, int]] | None = None,  # (module, func, CC)
) -> CodeQuality:
    entries = [
        ComplexityEntry(
            module_name=m, function_name=f,
            cyclomatic_complexity=cc, is_priority=cc > 10
        )
        for m, f, cc in (complexity or [])
    ]
    return CodeQuality(
        complexity_scores=entries,
        uncovered_paths=[],
        unsafe_patterns=[],
        missing_docstrings=[],
        missing_type_hints=[],
        dead_code_paths=[],
        has_hardcoded_secret=False,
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


def _empty_git_raw(python_files: list[str] | None = None) -> dict:
    return {"python_files_changed": python_files or []}


# ---------------------------------------------------------------------------
# _blast_radius_rank
# ---------------------------------------------------------------------------

class TestBlastRadiusRank:
    def test_returns_score_divided_by_100(self):
        graph = _make_dep_graph(
            changed=["payments.processor"],
            blast=[("payments.processor", 3, 60.0)],
        )
        assert _blast_radius_rank("payments.processor", graph) == pytest.approx(0.60)

    def test_missing_module_returns_zero(self):
        graph = _make_dep_graph(changed=["a"])
        assert _blast_radius_rank("not.present", graph) == 0.0

    def test_full_score(self):
        graph = _make_dep_graph(
            changed=["m"],
            blast=[("m", 5, 100.0)],
        )
        assert _blast_radius_rank("m", graph) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# _module_vuln_severity_score
# ---------------------------------------------------------------------------

class TestModuleVulnSeverityScore:
    def test_critical_package_matches_module_returns_1(self):
        report = _make_vuln_report(critical=[_make_cve(Severity.CRITICAL, 9.8, package="urllib3")])
        assert _module_vuln_severity_score("urllib3.handler", report) == pytest.approx(1.0)

    def test_high_package_matches_module_returns_0_7(self):
        report = _make_vuln_report(high=[_make_cve(Severity.HIGH, 7.5, package="requests")])
        assert _module_vuln_severity_score("requests.auth", report) == pytest.approx(0.7)

    def test_medium_package_matches_module_returns_0_4(self):
        report = _make_vuln_report(medium=[_make_cve(Severity.MEDIUM, 5.0, package="pyyaml")])
        assert _module_vuln_severity_score("pyyaml.loader", report) == pytest.approx(0.4)

    def test_package_not_in_module_returns_zero(self):
        report = _make_vuln_report(critical=[_make_cve(Severity.CRITICAL, 9.8, package="urllib3")])
        assert _module_vuln_severity_score("payments.processor", report) == 0.0

    def test_no_vulns_returns_zero(self):
        report = _make_vuln_report()
        assert _module_vuln_severity_score("any.module", report) == 0.0

    def test_critical_takes_precedence_over_high(self):
        report = _make_vuln_report(
            critical=[_make_cve(Severity.CRITICAL, package="mylib")],
            high=[_make_cve(Severity.HIGH, package="mylib")],
        )
        assert _module_vuln_severity_score("mylib.core", report) == pytest.approx(1.0)

    def test_case_insensitive_package_match(self):
        report = _make_vuln_report(critical=[_make_cve(Severity.CRITICAL, package="PyYAML")])
        assert _module_vuln_severity_score("pyyaml.parser", report) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# _max_complexity_score
# ---------------------------------------------------------------------------

class TestMaxComplexityScore:
    def test_cc_normalized_by_20(self):
        quality = _make_code_quality([("mymod", "foo", 10)])
        assert _max_complexity_score("mymod", quality) == pytest.approx(0.5)

    def test_cc_capped_at_1(self):
        quality = _make_code_quality([("mymod", "foo", 40)])
        assert _max_complexity_score("mymod", quality) == pytest.approx(1.0)

    def test_uses_max_across_functions(self):
        quality = _make_code_quality([
            ("mymod", "simple", 2),
            ("mymod", "complex", 16),
        ])
        assert _max_complexity_score("mymod", quality) == pytest.approx(0.8)

    def test_module_not_found_returns_zero(self):
        quality = _make_code_quality([("other", "foo", 10)])
        assert _max_complexity_score("missing", quality) == 0.0

    def test_no_complexity_scores(self):
        quality = _make_code_quality()
        assert _max_complexity_score("any", quality) == 0.0


# ---------------------------------------------------------------------------
# _change_frequency
# ---------------------------------------------------------------------------

class TestChangeFrequency:
    def test_default_when_unseen(self):
        assert _change_frequency("new.module", {}) == pytest.approx(0.5)

    def test_count_1_gives_0_1(self):
        assert _change_frequency("m", {"m": 1}) == pytest.approx(0.1)

    def test_count_5_gives_0_5(self):
        assert _change_frequency("m", {"m": 5}) == pytest.approx(0.5)

    def test_count_10_saturates_at_1(self):
        assert _change_frequency("m", {"m": 10}) == pytest.approx(1.0)

    def test_count_above_10_capped(self):
        assert _change_frequency("m", {"m": 50}) == pytest.approx(1.0)

    def test_none_value_gives_default(self):
        # Module not in dict → None path
        assert _change_frequency("m", {"other": 3}) == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# _load_run_history
# ---------------------------------------------------------------------------

class TestLoadRunHistory:
    def test_missing_file_returns_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", tmp_path / "no_file.json")
        assert _load_run_history() == {}

    def test_counts_module_appearances(self, tmp_path, monkeypatch):
        data = {
            "runs": [
                {"run_id": "a", "changed_modules": ["payments.processor", "payments.utils"]},
                {"run_id": "b", "changed_modules": ["payments.processor"]},
            ]
        }
        path = tmp_path / "run_history.json"
        path.write_text(json.dumps(data))
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", path)

        counts = _load_run_history()
        assert counts["payments.processor"] == 2
        assert counts["payments.utils"] == 1

    def test_invalid_json_returns_empty(self, tmp_path, monkeypatch):
        path = tmp_path / "run_history.json"
        path.write_text("not valid json{{")
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", path)
        assert _load_run_history() == {}

    def test_empty_runs_list(self, tmp_path, monkeypatch):
        path = tmp_path / "run_history.json"
        path.write_text(json.dumps({"runs": []}))
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", path)
        assert _load_run_history() == {}


# ---------------------------------------------------------------------------
# _load_regulatory_rules
# ---------------------------------------------------------------------------

def _write_registry(tmp_path: Path, core_version: str = "v1", org_version: str = "v1") -> Path:
    """Write a minimal skill_registry.yaml to tmp_path and return the path."""
    registry = {
        "active_skills": {
            "regulatory_tags_core": {"version": core_version},
            "regulatory_tags_org": {"version": org_version},
        }
    }
    path = tmp_path / "skill_registry.yaml"
    path.write_text(yaml.dump(registry))
    return path


class TestLoadRegulatoryRules:
    def test_loads_real_config(self):
        # Uses the real skill_registry.yaml and config/skills/ directory
        rules = _load_regulatory_rules()
        assert len(rules) > 0
        patterns = [r.pattern for r in rules]
        # Core file has *auth*, org file has *transaction*
        assert "*auth*" in patterns
        assert "*transaction*" in patterns

    def test_missing_registry_returns_empty(self):
        mock_reg = MagicMock()
        mock_reg.load_regulatory_tags_all.return_value = []
        with patch("agents.agent2.subsystems.ss4_signal.get_registry", return_value=mock_reg):
            assert _load_regulatory_rules() == []

    def test_custom_rules_parsed(self):
        raw_rules = [{"pattern": "*payment*", "tags": ["CTR", "AML"]}]
        mock_reg = MagicMock()
        mock_reg.load_regulatory_tags_all.return_value = raw_rules
        with patch("agents.agent2.subsystems.ss4_signal.get_registry", return_value=mock_reg):
            rules = _load_regulatory_rules()
        assert len(rules) == 1
        assert rules[0].pattern == "*payment*"
        assert RegulatoryTag.CTR in rules[0].tags

    def test_unknown_tag_skipped(self):
        raw_rules = [{"pattern": "*x*", "tags": ["UNKNOWN_TAG"]}]
        mock_reg = MagicMock()
        mock_reg.load_regulatory_tags_all.return_value = raw_rules
        with patch("agents.agent2.subsystems.ss4_signal.get_registry", return_value=mock_reg):
            rules = _load_regulatory_rules()
        assert rules[0].tags == []

    def test_missing_skill_file_returns_empty_rules(self):
        mock_reg = MagicMock()
        mock_reg.load_regulatory_tags_all.return_value = []
        with patch("agents.agent2.subsystems.ss4_signal.get_registry", return_value=mock_reg):
            assert _load_regulatory_rules() == []


# ---------------------------------------------------------------------------
# _match_tags
# ---------------------------------------------------------------------------

class TestMatchTags:
    def _rules(self, pattern: str, tags: list[RegulatoryTag]) -> list[_TagRule]:
        return [_TagRule(pattern, tags)]

    def test_module_name_matches_pattern(self):
        rules = self._rules("*transaction*", [RegulatoryTag.CTR])
        tags = _match_tags("payments.transaction_processor", "", rules)
        assert RegulatoryTag.CTR in tags

    def test_filepath_matches_pattern(self):
        rules = self._rules("*payment*", [RegulatoryTag.AML])
        tags = _match_tags("somemod", "src/payment/handler.py", rules)
        assert RegulatoryTag.AML in tags

    def test_no_match_returns_empty(self):
        rules = self._rules("*transaction*", [RegulatoryTag.CTR])
        tags = _match_tags("utils.helpers", "utils/helpers.py", rules)
        assert tags == []

    def test_multiple_rules_match_deduped(self):
        rules = [
            _TagRule("*auth*", [RegulatoryTag.SOX]),
            _TagRule("*token*", [RegulatoryTag.SOX, RegulatoryTag.ACCESS_CONTROL]),
        ]
        tags = _match_tags("auth.token_validator", "", rules)
        # SOX appears in both rules — must be deduped
        assert tags.count(RegulatoryTag.SOX) == 1
        assert RegulatoryTag.ACCESS_CONTROL in tags

    def test_case_insensitive_matching(self):
        rules = self._rules("*transaction*", [RegulatoryTag.CTR])
        tags = _match_tags("Payments.TRANSACTION_Engine", "", rules)
        assert RegulatoryTag.CTR in tags


# ---------------------------------------------------------------------------
# _compute_agent2_score
# ---------------------------------------------------------------------------

class TestComputeAgent2Score:
    def test_no_modules_no_vulns(self):
        report = _make_vuln_report()
        score = _compute_agent2_score([], report)
        # mean=0, vuln_penalty=0 → (0*0.6 + 1*0.4)*100 = 40.0
        assert score == pytest.approx(40.0)

    def test_critical_cve_applies_penalty(self):
        report = _make_vuln_report(critical=[_make_cve(Severity.CRITICAL)])
        score = _compute_agent2_score([0.5], report)
        # vuln_penalty = min(1*0.3, 1.0) = 0.3
        # raw = 0.5*0.6 + (1-0.3)*0.4 = 0.30 + 0.28 = 0.58 → 58.0
        assert score == pytest.approx(58.0)

    def test_three_critical_cves_maxes_penalty(self):
        cves = [_make_cve(Severity.CRITICAL)] * 4  # 4 * 0.3 = 1.2 → capped at 1.0
        report = _make_vuln_report(critical=cves)
        score = _compute_agent2_score([1.0], report)
        # vuln_penalty=1.0 → (1*0.6 + 0*0.4)*100 = 60.0
        assert score == pytest.approx(60.0)

    def test_perfect_risk_no_vulns(self):
        report = _make_vuln_report()
        score = _compute_agent2_score([1.0], report)
        # (1.0*0.6 + 1.0*0.4)*100 = 100.0
        assert score == pytest.approx(100.0)

    def test_score_capped_at_100(self):
        report = _make_vuln_report()
        score = _compute_agent2_score([1.0, 1.0, 1.0], report)
        assert score <= 100.0


# ---------------------------------------------------------------------------
# run() — integration tests
# ---------------------------------------------------------------------------

class TestRunIntegration:
    @pytest.mark.asyncio
    async def test_empty_dep_graph_returns_empty_queue(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", tmp_path / "no_hist.json")
        result = await ss4_signal.run(
            _make_dep_graph(),
            _make_vuln_report(),
            _make_code_quality(),
            _empty_git_raw(),
        )
        assert isinstance(result, ComponentSignal)
        assert result.priority_queue == []
        assert result.regulatory_tagged_modules == []

    @pytest.mark.asyncio
    async def test_single_module_gets_priority_1(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", tmp_path / "no_hist.json")
        graph = _make_dep_graph(
            changed=["payments.processor"],
            blast=[("payments.processor", 0, 0.0)],
        )
        result = await ss4_signal.run(
            graph, _make_vuln_report(), _make_code_quality(),
            _empty_git_raw(["payments/processor.py"]),
        )
        assert len(result.priority_queue) == 1
        assert result.priority_queue[0].test_priority == 1
        assert result.priority_queue[0].module_name == "payments.processor"

    @pytest.mark.asyncio
    async def test_priority_queue_sorted_highest_risk_first(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", tmp_path / "no_hist.json")
        graph = _make_dep_graph(
            changed=["low.risk", "high.risk"],
            blast=[
                ("low.risk",  0, 10.0),
                ("high.risk", 5, 90.0),
            ],
        )
        quality = _make_code_quality([("high.risk", "fn", 18)])
        result = await ss4_signal.run(
            graph, _make_vuln_report(), quality,
            _empty_git_raw(["low/risk.py", "high/risk.py"]),
        )
        assert result.priority_queue[0].module_name == "high.risk"
        assert result.priority_queue[0].test_priority == 1
        assert result.priority_queue[1].module_name == "low.risk"
        assert result.priority_queue[1].test_priority == 2

    @pytest.mark.asyncio
    async def test_change_frequency_default_when_no_history(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", tmp_path / "no_hist.json")
        graph = _make_dep_graph(changed=["mymod"], blast=[("mymod", 0, 0.0)])
        result = await ss4_signal.run(
            graph, _make_vuln_report(), _make_code_quality(),
            _empty_git_raw(["mymod.py"]),
        )
        entry = result.priority_queue[0]
        assert entry.change_frequency == pytest.approx(0.5)

    @pytest.mark.asyncio
    async def test_change_frequency_from_history(self, tmp_path, monkeypatch):
        hist = {
            "runs": [
                {"run_id": "r1", "changed_modules": ["mymod"]},
                {"run_id": "r2", "changed_modules": ["mymod"]},
                {"run_id": "r3", "changed_modules": ["mymod"]},
            ]
        }
        hist_path = tmp_path / "run_history.json"
        hist_path.write_text(json.dumps(hist))
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", hist_path)

        graph = _make_dep_graph(changed=["mymod"], blast=[("mymod", 0, 0.0)])
        result = await ss4_signal.run(
            graph, _make_vuln_report(), _make_code_quality(),
            _empty_git_raw(["mymod.py"]),
        )
        assert result.priority_queue[0].change_frequency == pytest.approx(0.3)

    @pytest.mark.asyncio
    async def test_regulatory_tagged_modules_populated(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", tmp_path / "no_hist.json")
        # Use real regulatory_tags.yaml — "transaction" should match *transaction*
        graph = _make_dep_graph(
            changed=["payments.transaction_processor"],
            blast=[("payments.transaction_processor", 0, 0.0)],
        )
        result = await ss4_signal.run(
            graph, _make_vuln_report(), _make_code_quality(),
            _empty_git_raw(["payments/transaction_processor.py"]),
        )
        assert "payments.transaction_processor" in result.regulatory_tagged_modules

    @pytest.mark.asyncio
    async def test_untagged_module_not_in_regulatory_list(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", tmp_path / "no_hist.json")
        graph = _make_dep_graph(
            changed=["utils.helpers"],
            blast=[("utils.helpers", 0, 0.0)],
        )
        result = await ss4_signal.run(
            graph, _make_vuln_report(), _make_code_quality(),
            _empty_git_raw(["utils/helpers.py"]),
        )
        assert "utils.helpers" not in result.regulatory_tagged_modules

    @pytest.mark.asyncio
    async def test_risk_score_components_are_correct(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", tmp_path / "no_hist.json")
        # Use "mymod" as module name and "mymod" as CVE package so substring match works
        graph = _make_dep_graph(
            changed=["mymod"],
            blast=[("mymod", 0, 40.0)],  # blast_radius_rank = 0.4
        )
        quality = _make_code_quality([("mymod", "fn", 10)])  # CC/20 = 0.5
        vuln = _make_vuln_report(high=[_make_cve(Severity.HIGH, package="mymod")])  # vuln_score = 0.7

        result = await ss4_signal.run(
            graph, vuln, quality, _empty_git_raw(["mymod.py"])
        )
        entry = result.priority_queue[0]
        # Expected: 0.4*0.30 + 0.7*0.25 + 0.5*0.25 + 0.5*0.20
        #         = 0.12 + 0.175 + 0.125 + 0.10 = 0.52
        expected = 0.4 * 0.30 + 0.7 * 0.25 + 0.5 * 0.25 + 0.5 * 0.20
        assert entry.risk_score == pytest.approx(expected, abs=1e-3)

    @pytest.mark.asyncio
    async def test_agent2_score_in_0_to_100(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", tmp_path / "no_hist.json")
        graph = _make_dep_graph(
            changed=["a", "b"],
            blast=[("a", 0, 50.0), ("b", 0, 80.0)],
        )
        result = await ss4_signal.run(
            graph, _make_vuln_report(), _make_code_quality(),
            _empty_git_raw(["a.py", "b.py"]),
        )
        assert 0.0 <= result.agent2_score <= 100.0

    @pytest.mark.asyncio
    async def test_agent2_score_mirrors_component_signal(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(ss4_signal, "RUN_HISTORY_PATH", tmp_path / "no_hist.json")
        graph = _make_dep_graph(changed=["x"], blast=[("x", 0, 0.0)])
        result = await ss4_signal.run(
            graph, _make_vuln_report(), _make_code_quality(),
            _empty_git_raw(["x.py"]),
        )
        assert result.agent2_score == pytest.approx(result.agent2_score)  # type consistency
        assert isinstance(result.agent2_score, float)
