"""
agents/agent5/__init__.py
=========================
Agent 5 — Domain Edge Case Engine

INPUT:  Agent4Output + Agent2Output
OUTPUT: Agent5Output (core/contracts.py)

Enriches Agent 4's test cases with org-specific banking domain knowledge.
Reads regulatory_tagged_modules from Agent 2 and matches against
regulatory_tags skill YAMLs. Always runs AFTER Agent 4, BEFORE Agent 6.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from core.skill_registry import get_registry
from core.contracts import (
    Agent2Output,
    Agent4Output,
    Agent5Output,
    DomainEdgeCase,
    RegulatoryTag,
    TestCase,
    TestCaseType,
)

log = logging.getLogger(__name__)

_RUN_HISTORY_PATH = Path(__file__).parent.parent.parent / "output" / "run_history.json"


# ---------------------------------------------------------------------------
# Skill loading
# ---------------------------------------------------------------------------

def _load_regulatory_skill_rules() -> list[dict]:
    """Load and merge rules from both core and org regulatory tag skill files."""
    return get_registry().load_regulatory_tags_all()


# ---------------------------------------------------------------------------
# Skill health check helper
# ---------------------------------------------------------------------------

def _has_degrading_trend(rule_ref: str) -> bool:
    """Check run_history.json for degrading confidence on this rule."""
    if not _RUN_HISTORY_PATH.exists():
        return False
    try:
        data = json.loads(_RUN_HISTORY_PATH.read_text())
        for run in data.get("runs", []):
            for pattern_stat in run.get("pattern_stats", []):
                if (pattern_stat.get("rule_ref") == rule_ref
                        and pattern_stat.get("confidence", {}).get("trend") == "degrading"):
                    return True
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def run(
    agent4: Agent4Output,
    agent2: Agent2Output,
) -> Agent5Output:
    """Inject org-specific domain edge cases and merge with Agent 4 test cases.

    Args:
        agent4: Agent4Output from Agent 4
        agent2: Agent2Output from Agent 2

    Returns:
        Agent5Output with merged_test_cases = agent4 cases + domain cases.
    """
    # --- Step 1: Load domain packs ------------------------------------------
    rules = _load_regulatory_skill_rules()

    # --- Step 2: Match and inject -------------------------------------------
    # Build source_gap set from agent4 cases for deduplication
    existing_gaps: set[str] = set()
    for tc in agent4.test_cases:
        if tc.source_gap:
            existing_gaps.add(tc.source_gap)

    domain_edge_cases: list[DomainEdgeCase] = []
    domain_test_cases: list[TestCase]       = []
    tags_triggered:    set[RegulatoryTag]   = set()
    warnings_generated: list[str]          = []

    for module_name in agent2.component_signal.regulatory_tagged_modules:
        # Find tags for this module
        module_tags: list[RegulatoryTag] = []
        for entry in agent2.component_signal.priority_queue:
            if entry.module_name == module_name:
                module_tags = entry.regulatory_tags
                break

        for tag in module_tags:
            for rule in rules:
                rule_tags: list[str] = rule.get("tags", [])
                rule_tags_upper = [t.upper() for t in rule_tags]
                if tag.value.upper() not in rule_tags_upper:
                    continue

                edge_cases_list: list[dict] = rule.get("edge_cases", [])
                for ec in edge_cases_list:
                    rule_ref   = ec.get("rule_ref", "unknown")
                    source_gap = f"domain_rule:{rule_ref}"

                    # Deduplicate
                    if source_gap in existing_gaps:
                        continue

                    # Skill health check
                    if _has_degrading_trend(rule_ref):
                        warnings_generated.append(
                            f"Domain rule {rule_ref} has degrading confidence — review before use"
                        )

                    # Create DomainEdgeCase
                    dec = DomainEdgeCase(
                        triggered_by_tag=tag,
                        module_name=module_name,
                        edge_case_description=ec.get("description", ""),
                        test_inputs=dict(ec.get("inputs", {})),
                        expected_behaviour=ec.get("expected", ""),
                        rule_reference=rule_ref,
                    )
                    domain_edge_cases.append(dec)

                    # Convert to TestCase
                    test_case = TestCase(
                        test_id=f"domain_{tag.value}_{rule_ref}",
                        module_name=module_name,
                        function_name="unknown",
                        test_type=TestCaseType.REGULATORY,
                        description=ec.get("description", ""),
                        preconditions=[],
                        inputs=dict(ec.get("inputs", {})),
                        expected_outcome=ec.get("expected", ""),
                        source_ac=None,
                        source_gap=source_gap,
                        risk_score=80.0,
                        regulatory_tags=[tag],
                        requires_mock=[],
                        pattern_id=None,
                    )
                    domain_test_cases.append(test_case)
                    existing_gaps.add(source_gap)
                    tags_triggered.add(tag)

    # --- Step 3: Build merged list ------------------------------------------
    merged_test_cases = list(agent4.test_cases) + domain_test_cases

    return Agent5Output(
        edge_cases=domain_edge_cases,
        tags_triggered=sorted(tags_triggered, key=lambda t: t.value),
        merged_test_cases=merged_test_cases,
    )
