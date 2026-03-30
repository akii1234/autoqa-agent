"""
agents/agent3/__init__.py
=========================
Agent 3 — Reconciler

Merges Agent 1 (ticket quality) and Agent 2 (repo intelligence) outputs.
Finds gaps between what the ticket says should be built and what the code
actually does. Produces Agent3Output including reconciliation_score.

INPUT:  TicketQualityOutput (from Agent 1) + Agent2Output (from Agent 2)
OUTPUT: Agent3Output (core/contracts.py)
"""

from __future__ import annotations

from core.contracts import (
    Agent2Output,
    Agent3Output,
    ReconciliationGap,
    TicketQualityOutput,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_STOPWORDS: frozenset[str] = frozenset({
    "that", "with", "from", "this", "when", "then", "given",
    "should", "must", "will", "have", "been", "they", "their",
    "also", "each", "which", "where", "what", "return", "returns",
})

_HIGH_GAP_PENALTY: float = 10.0


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _extract_keywords(text: str) -> list[str]:
    """Extract meaningful keywords from AC text.

    - Lowercase all words
    - Keep only words longer than 3 characters
    - Remove stopwords
    """
    words = text.lower().split()
    # Strip punctuation from each word
    cleaned = []
    for w in words:
        w = w.strip(".,;:!?()[]{}\"'")
        if len(w) > 3 and w not in _STOPWORDS:
            cleaned.append(w)
    return cleaned


def _module_search_string(module_name: str) -> str:
    """Build the searchable string for a module (dotted name + last segment)."""
    last_segment = module_name.split(".")[-1]
    return f"{module_name} {last_segment}"


# ---------------------------------------------------------------------------
# Step 1: AC → code path matching
# ---------------------------------------------------------------------------

def _match_ac_to_code(
    ac_text: str,
    is_testable: bool,
    changed_modules: list[str],
    function_names_by_module: dict[str, list[str]],
    gaps: list[ReconciliationGap],
) -> str | None:
    """Try to match an AC against changed modules. Returns matched module or None."""
    keywords = _extract_keywords(ac_text)
    if not keywords:
        return None

    for module_name in changed_modules:
        search_str = _module_search_string(module_name)
        func_names = function_names_by_module.get(module_name, [])

        for keyword in keywords:
            if keyword in search_str:
                return module_name
            if any(keyword in fn.lower() for fn in func_names):
                return module_name

    # No match — create gap
    severity = "high" if is_testable else "medium"
    gaps.append(
        ReconciliationGap(
            gap_type="ac_no_code_path",
            description=f"AC has no matching code path: {ac_text[:80]}",
            module_name=None,
            ac_text=ac_text,
            severity=severity,
            edge_case_seed=f"Test that: {ac_text}",
        )
    )
    return None


# ---------------------------------------------------------------------------
# Step 2: code path → AC matching
# ---------------------------------------------------------------------------

def _match_module_to_ac(
    module_name: str,
    all_ac_texts: list[str],
    all_ac_keywords: list[list[str]],
    gaps: list[ReconciliationGap],
) -> str | None:
    """Try to match a changed module against ACs. Returns matched AC text or None."""
    short_name = module_name.split(".")[-1]

    for ac_text, ac_kws in zip(all_ac_texts, all_ac_keywords):
        if short_name in ac_text.lower():
            return ac_text
        if short_name in ac_kws:
            return ac_text

    # No match
    gaps.append(
        ReconciliationGap(
            gap_type="code_path_no_ac",
            description=f"Changed module has no AC: {module_name}",
            module_name=module_name,
            ac_text=None,
            severity="medium",
            edge_case_seed=f"Verify behaviour of {module_name} — no AC found",
        )
    )
    return None


# ---------------------------------------------------------------------------
# Step 3: Regulatory gaps
# ---------------------------------------------------------------------------

def _check_regulatory_gaps(
    agent2: Agent2Output,
    all_ac_texts: list[str],
    gaps: list[ReconciliationGap],
) -> None:
    """Create regulatory_gap entries for tagged modules with no regulatory AC."""
    for module_name in agent2.component_signal.regulatory_tagged_modules:
        # Find the ComponentRiskEntry to get tags
        tags = []
        for entry in agent2.component_signal.priority_queue:
            if entry.module_name == module_name:
                tags = entry.regulatory_tags
                break

        if not tags:
            continue

        # Check if any AC mentions any of the tag values
        tag_values = [t.value.lower() for t in tags]
        combined_acs = " ".join(all_ac_texts).lower()
        if any(tv in combined_acs for tv in tag_values):
            continue

        # No AC mentions any tag — regulatory gap
        gaps.append(
            ReconciliationGap(
                gap_type="regulatory_gap",
                description=(
                    f"Module {module_name} tagged {[t.value for t in tags]} "
                    f"but no regulatory AC found"
                ),
                module_name=module_name,
                ac_text=None,
                severity="high",
                edge_case_seed=(
                    f"Add regulatory test for {[t.value for t in tags]} in {module_name}"
                ),
            )
        )


# ---------------------------------------------------------------------------
# Step 4: Assumption gaps
# ---------------------------------------------------------------------------

def _check_assumption_gaps(
    agent2: Agent2Output,
    gaps: list[ReconciliationGap],
) -> None:
    """Create assumption_gap entries for non-halting unsafe patterns."""
    for pattern in agent2.code_quality.unsafe_patterns:
        if pattern.is_halting:
            continue
        gaps.append(
            ReconciliationGap(
                gap_type="assumption_gap",
                description=(
                    f"Code assumption not in ticket: {pattern.pattern_type} "
                    f"at {pattern.module_name} line {pattern.line_number}"
                ),
                module_name=pattern.module_name,
                ac_text=None,
                severity="medium",
                edge_case_seed=(
                    f"Test {pattern.pattern_type} handling in {pattern.module_name}"
                ),
            )
        )


# ---------------------------------------------------------------------------
# Step 5: Reconciliation score
# ---------------------------------------------------------------------------

def _compute_reconciliation_score(
    ac_to_code_coverage: dict[str, str | None],
    changed_modules: list[str],
    all_gaps: list[ReconciliationGap],
) -> float:
    """Compute reconciliation_score (0–100)."""
    total_acs = len(ac_to_code_coverage)
    total_modules = len(changed_modules)

    # Special cases
    if total_acs == 0:
        return 40.0
    if total_modules == 0:
        return 50.0

    matched_acs = sum(1 for v in ac_to_code_coverage.values() if v is not None)
    high_gaps = [g for g in all_gaps if g.severity == "high"]

    base_score = (matched_acs / total_acs) * 100.0
    penalty = len(high_gaps) * _HIGH_GAP_PENALTY
    return max(round(base_score - penalty, 2), 0.0)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def run(ticket: TicketQualityOutput, agent2: Agent2Output) -> Agent3Output:
    """Reconcile Jira intent vs Git implementation. Produce gap list + reconciliation_score.

    Args:
        ticket: TicketQualityOutput from Agent 1
        agent2: Agent2Output from Agent 2

    Returns:
        Agent3Output with gap analysis and reconciliation_score.
    """
    acs = ticket.acceptance_criteria
    changed_modules = agent2.dependency_graph.changed_modules

    # Pre-compute per-module function name lookup
    function_names_by_module: dict[str, list[str]] = {}
    for entry in agent2.code_quality.complexity_scores:
        function_names_by_module.setdefault(entry.module_name, []).append(
            entry.function_name
        )

    # Pre-compute AC text lists and keyword lists for reuse
    all_ac_texts = [ac.text for ac in acs]
    all_ac_keywords = [_extract_keywords(t) for t in all_ac_texts]

    all_gaps: list[ReconciliationGap] = []

    # --- Step 1: AC → code path -------------------------------------------------
    ac_to_code_coverage: dict[str, str | None] = {}
    for ac in acs:
        matched = _match_ac_to_code(
            ac_text=ac.text,
            is_testable=ac.is_testable,
            changed_modules=changed_modules,
            function_names_by_module=function_names_by_module,
            gaps=all_gaps,
        )
        ac_to_code_coverage[ac.text] = matched

    # --- Step 2: code path → AC ------------------------------------------------
    code_to_ac_coverage: dict[str, str | None] = {}
    for module_name in changed_modules:
        matched = _match_module_to_ac(
            module_name=module_name,
            all_ac_texts=all_ac_texts,
            all_ac_keywords=all_ac_keywords,
            gaps=all_gaps,
        )
        code_to_ac_coverage[module_name] = matched

    # --- Step 3: Regulatory gaps -----------------------------------------------
    _check_regulatory_gaps(agent2, all_ac_texts, all_gaps)

    # --- Step 4: Assumption gaps -----------------------------------------------
    _check_assumption_gaps(agent2, all_gaps)

    # --- Step 5: Reconciliation score ------------------------------------------
    reconciliation_score = _compute_reconciliation_score(
        ac_to_code_coverage, changed_modules, all_gaps
    )

    # --- Step 6: Edge case seeds -----------------------------------------------
    edge_case_seeds: list[str] = []
    seen_seeds: set[str] = set()
    for gap in all_gaps:
        if gap.edge_case_seed and gap.edge_case_seed not in seen_seeds:
            seen_seeds.add(gap.edge_case_seed)
            edge_case_seeds.append(gap.edge_case_seed)
    for ticket_gap in ticket.gaps:
        if ticket_gap not in seen_seeds:
            seen_seeds.add(ticket_gap)
            edge_case_seeds.append(ticket_gap)

    return Agent3Output(
        ac_to_code_coverage=ac_to_code_coverage,
        code_to_ac_coverage=code_to_ac_coverage,
        gaps=all_gaps,
        reconciliation_score=reconciliation_score,
        edge_case_seeds=edge_case_seeds,
    )
