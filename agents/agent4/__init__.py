"""
agents/agent4/__init__.py
=========================
Agent 4 — Test Case Generator

INPUT:  TicketQualityOutput + Agent2Output + Agent3Output
OUTPUT: Agent4Output (core/contracts.py)

Decision flow:
  1. Load test_patterns skill from skill_registry
  2. For each module in priority_queue (highest risk first),
     check pattern match → use scaffold; else → call LLM
  3. Add edge_case_seeds from agent3 as seed TestCases
  4. Skip modules in dead_code_paths
"""

from __future__ import annotations

import logging
from pathlib import Path
from uuid import uuid4

from core.skill_registry import get_registry
from core.contracts import (
    Agent2Output,
    Agent3Output,
    Agent4Output,
    ComponentRiskEntry,
    RegulatoryTag,
    TestCase,
    TestCaseType,
    TicketQualityOutput,
)
from core.llm_provider import LLMProviderError, get_provider

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pattern data class
# ---------------------------------------------------------------------------

class _Pattern:
    """Lightweight holder for one loaded test pattern."""
    __slots__ = (
        "pattern_id", "regulatory_tags", "keywords",
        "confidence_score", "test_type", "description",
        "parametrize_hint", "required_mocks",
    )

    def __init__(self, data: dict) -> None:
        self.pattern_id      = data["pattern_id"]
        trigger              = data.get("trigger", {})
        self.regulatory_tags = [t.upper() for t in trigger.get("regulatory_tags", [])]
        self.keywords        = [k.lower() for k in trigger.get("function_signature_contains", [])]
        conf                 = data.get("confidence", {})
        self.confidence_score = float(conf.get("score", 0.0))
        tmpl                 = data.get("template", {})
        self.test_type       = tmpl.get("test_type", "negative").upper()
        self.description     = tmpl.get("description", "")
        self.parametrize_hint = tmpl.get("parametrize_hint", "")
        self.required_mocks  = tmpl.get("required_mocks", [])


# ---------------------------------------------------------------------------
# Skill loading
# ---------------------------------------------------------------------------

def _load_test_patterns() -> list[_Pattern]:
    """Load active test patterns from skill_registry → config/skills/."""
    raw = get_registry().load_test_patterns()
    return [_Pattern(p) for p in raw]


# ---------------------------------------------------------------------------
# Pattern matching
# ---------------------------------------------------------------------------

def _match_pattern(
    patterns: list[_Pattern],
    regulatory_tags: list[RegulatoryTag],
    function_name: str,
) -> _Pattern | None:
    """Return first pattern whose triggers match, or None."""
    tag_values = {t.value.upper() for t in regulatory_tags}
    fn_lower   = function_name.lower()

    for pat in patterns:
        if pat.confidence_score <= 0.80:
            continue
        # Tag overlap — empty trigger list matches everything
        if pat.regulatory_tags and not (set(pat.regulatory_tags) & tag_values):
            continue
        # Keyword in function name
        if not any(kw in fn_lower for kw in pat.keywords):
            continue
        return pat
    return None


# ---------------------------------------------------------------------------
# Pattern-based generation
# ---------------------------------------------------------------------------

def _generate_from_pattern(
    pattern: _Pattern,
    module_name: str,
    function_name: str,
    source_ac: str | None,
    risk_score: float,
    regulatory_tags: list[RegulatoryTag],
) -> list[TestCase]:
    """Generate one TestCase per parametrize_hint entry."""
    hints = [h.strip() for h in pattern.parametrize_hint.split(",") if h.strip()]
    cases: list[TestCase] = []
    for hint in hints:
        try:
            tt = TestCaseType[pattern.test_type]
        except KeyError:
            tt = TestCaseType.NEGATIVE
        cases.append(
            TestCase(
                test_id=f"{pattern.pattern_id}_{function_name}_{hint}",
                module_name=module_name,
                function_name=function_name,
                test_type=tt,
                description=f"{pattern.description} [{hint}]",
                preconditions=[],
                inputs={"scenario": hint},
                expected_outcome="See pattern template — LLM will fill during test writing",
                source_ac=source_ac,
                source_gap=None,
                risk_score=risk_score,
                regulatory_tags=regulatory_tags,
                requires_mock=list(pattern.required_mocks),
                pattern_id=pattern.pattern_id,
            )
        )
    return cases


# ---------------------------------------------------------------------------
# LLM-based generation
# ---------------------------------------------------------------------------

async def _generate_from_llm(
    llm,
    module_name: str,
    function_name: str,
    source_ac: str | None,
    edge_case_seeds: list[str],
    risk_score: float,
    regulatory_tags: list[RegulatoryTag],
) -> list[TestCase]:
    """Call LLM to generate test cases for a function. Returns [] on failure."""
    system = (
        "You are a senior QA engineer generating test cases for a "
        "regulated-industry Python codebase. Return only valid JSON. "
        "No explanation, no markdown fences."
    )
    prompt = (
        f"Generate test cases for this Python function.\n\n"
        f"Module: {module_name}\n"
        f"Function: {function_name}\n"
        f"Source AC: {source_ac or 'No AC available — infer from function name'}\n"
        f"Regulatory tags: {[t.value for t in regulatory_tags]}\n"
        f"Related gaps to address: {edge_case_seeds[:3]}\n\n"
        f'Return a JSON array of test case objects. Each object must have:\n'
        f'{{\n'
        f'  "function_name": "{function_name}",\n'
        f'  "test_type": "happy_path" | "boundary" | "negative" | "regulatory" | "async_edge",\n'
        f'  "description": "plain English description of what this test verifies",\n'
        f'  "inputs": {{"param_name": "example_value"}},\n'
        f'  "expected_outcome": "what should happen",\n'
        f'  "requires_mock": ["dependency_name"]\n'
        f"}}\n\n"
        f"Generate between 2 and 4 test cases. Cover happy path + at least one "
        f"edge case. If regulatory tags present, include a regulatory test case. "
        f"Return only the JSON array. No other text."
    )
    try:
        response = await llm.complete_json(prompt, system)
        if not isinstance(response, list):
            response = [response]
        cases: list[TestCase] = []
        for i, item in enumerate(response):
            try:
                tt_str = str(item.get("test_type", "negative")).upper()
                try:
                    tt = TestCaseType[tt_str]
                except KeyError:
                    tt = TestCaseType.NEGATIVE
                cases.append(
                    TestCase(
                        test_id=f"llm_{function_name}_{i}",
                        module_name=module_name,
                        function_name=item.get("function_name", function_name),
                        test_type=tt,
                        description=str(item.get("description", "")),
                        preconditions=[],
                        inputs=dict(item.get("inputs", {})),
                        expected_outcome=str(item.get("expected_outcome", "")),
                        source_ac=source_ac,
                        source_gap=None,
                        risk_score=risk_score,
                        regulatory_tags=regulatory_tags,
                        requires_mock=list(item.get("requires_mock", [])),
                        pattern_id=None,
                    )
                )
            except Exception as exc:
                log.warning("Could not parse LLM test case item: %s", exc)
        return cases
    except LLMProviderError as exc:
        log.warning(
            "LLM generation failed for %s.%s: %s — skipping",
            module_name, function_name, exc,
        )
        return []


# ---------------------------------------------------------------------------
# Edge case seed helper
# ---------------------------------------------------------------------------

def _infer_module_from_seed(seed: str, modules_to_test: list[str]) -> str:
    """Find module with most keyword overlap with seed text, else first module."""
    if not modules_to_test:
        return "unknown"
    seed_lower = seed.lower()
    best_module = modules_to_test[0]
    best_score  = 0
    for module_name in modules_to_test:
        parts = module_name.lower().replace(".", " ").split()
        score = sum(1 for p in parts if p in seed_lower)
        if score > best_score:
            best_score = score
            best_module = module_name
    return best_module


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def run(
    ticket: TicketQualityOutput,
    agent2: Agent2Output,
    agent3: Agent3Output,
) -> Agent4Output:
    """Generate structured test cases from reconciled context.

    Args:
        ticket: TicketQualityOutput from Agent 1
        agent2: Agent2Output from Agent 2
        agent3: Agent3Output from Agent 3

    Returns:
        Agent4Output with structured TestCase list.
    """
    # --- Step 1: Load skill layer -------------------------------------------
    patterns = _load_test_patterns()

    llm = get_provider()

    # --- Step 2: Build module work list ------------------------------------
    dead_code  = set(agent2.code_quality.dead_code_paths)
    modules_to_test = [
        entry.module_name
        for entry in agent2.component_signal.priority_queue
        if entry.module_name not in dead_code
    ]

    # Build lookup maps
    entry_by_module: dict[str, ComponentRiskEntry] = {
        e.module_name: e for e in agent2.component_signal.priority_queue
    }
    funcs_by_module: dict[str, list[str]] = {}
    for ce in agent2.code_quality.complexity_scores:
        funcs_by_module.setdefault(ce.module_name, []).append(ce.function_name)

    # AC reverse map: module → first matching AC text
    module_to_ac: dict[str, str | None] = {}
    for ac_text, mod in agent3.ac_to_code_coverage.items():
        if mod is not None and mod not in module_to_ac:
            module_to_ac[mod] = ac_text

    # --- Step 3: Generate test cases per module ----------------------------
    all_test_cases: list[TestCase] = []
    modules_covered: list[str] = []
    modules_skipped: list[str] = []

    for module_name in modules_to_test:
        entry    = entry_by_module.get(module_name)
        if entry is None:
            modules_skipped.append(module_name)
            continue

        reg_tags     = entry.regulatory_tags
        risk_score   = entry.risk_score
        source_ac    = module_to_ac.get(module_name)
        func_names   = funcs_by_module.get(module_name, [module_name.split(".")[-1]])

        module_cases: list[TestCase] = []
        for fn_name in func_names:
            matched = _match_pattern(patterns, reg_tags, fn_name)
            if matched:
                module_cases.extend(
                    _generate_from_pattern(matched, module_name, fn_name,
                                           source_ac, risk_score, reg_tags)
                )
            else:
                llm_cases = await _generate_from_llm(
                    llm, module_name, fn_name, source_ac,
                    agent3.edge_case_seeds, risk_score, reg_tags,
                )
                module_cases.extend(llm_cases)

        if module_cases:
            modules_covered.append(module_name)
        else:
            modules_skipped.append(module_name)
        all_test_cases.extend(module_cases)

    # --- Step 4: Edge case seeds ------------------------------------------
    existing_descriptions = {tc.description for tc in all_test_cases}
    for seed in agent3.edge_case_seeds:
        if any(seed in desc for desc in existing_descriptions):
            continue
        all_test_cases.append(
            TestCase(
                test_id=f"seed_{uuid4().hex[:8]}",
                module_name=_infer_module_from_seed(seed, modules_to_test),
                function_name="unknown",
                test_type=TestCaseType.NEGATIVE,
                description=seed,
                preconditions=[],
                inputs={},
                expected_outcome="Verify behaviour described in reconciliation gap",
                source_ac=None,
                source_gap=seed,
                risk_score=50.0,
                requires_mock=[],
                pattern_id=None,
            )
        )

    return Agent4Output(
        test_cases=all_test_cases,
        total_generated=len(all_test_cases),
        modules_covered=modules_covered,
        modules_skipped=modules_skipped,
    )
