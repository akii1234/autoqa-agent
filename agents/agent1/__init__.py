"""
agents/agent1/__init__.py
=========================
Agent 1 — Jira Quality Checker

INPUT:  raw dict from core/jira_fetcher.py
OUTPUT: TicketQualityOutput (core/contracts.py)

Scoring formula:
  ticket_quality_score =
    (ac_completeness_score   * 0.40)
    + ((100 - ambiguity_score) * 0.25)
    + (linked_coverage_score   * 0.20)
    + (context_sufficiency_score * 0.15)
"""

from __future__ import annotations

import re

from core.contracts import AcceptanceCriterion, TicketQualityOutput

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Vague words that reduce clarity and make ACs hard to test
_VAGUE_WORDS: frozenset[str] = frozenset(
    {"should", "maybe", "might", "appropriate", "reasonable"}
)

# Each occurrence of a vague word adds this many points to ambiguity_score
_VAGUE_PENALTY_PER_WORD: float = 15.0

# Each non-testable AC deducts this many points from ac_completeness_score
_UNTESTABLE_AC_PENALTY: float = 15.0

# Minimum floor for linked_coverage_score when no linked issues exist
_LINKED_FLOOR: float = 20.0

# linked_coverage_score boost per linked issue (capped at 100)
_LINKED_BOOST_PER_ISSUE: float = 20.0

# If description word count < this threshold, cap context_sufficiency_score at 40
_DESCRIPTION_MIN_WORDS: int = 50

# Full context_sufficiency_score (100) is reached at this word count
_DESCRIPTION_FULL_WORDS: int = 200


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _parse_ac_list(raw: list) -> list[AcceptanceCriterion]:
    """Convert a list of AcceptanceCriterion objects or dicts to typed models."""
    result: list[AcceptanceCriterion] = []
    for item in raw:
        if isinstance(item, AcceptanceCriterion):
            result.append(item)
        elif isinstance(item, dict):
            result.append(AcceptanceCriterion.model_validate(item))
    return result


def _count_vague_words(texts: list[str]) -> int:
    """Count total vague word occurrences across all text strings."""
    combined = " ".join(texts)
    total = 0
    for word in _VAGUE_WORDS:
        total += len(re.findall(rf"\b{re.escape(word)}\b", combined, re.IGNORECASE))
    return total


def _score_ac_completeness(
    acs: list[AcceptanceCriterion], gaps: list[str]
) -> float:
    """Compute ac_completeness_score (0–100) and populate gaps in-place."""
    if not acs:
        gaps.append("No acceptance criteria found")
        return 0.0

    score = 100.0
    for ac in acs:
        if not ac.is_testable:
            score -= _UNTESTABLE_AC_PENALTY
            snippet = ac.text[:60].strip()
            gaps.append(f"AC not testable: '{snippet}{'...' if len(ac.text) > 60 else ''}'")

    return max(0.0, score)


def _score_ambiguity(acs: list[AcceptanceCriterion]) -> float:
    """Compute ambiguity_score (0–100). Lower = clearer ticket."""
    texts = [ac.text for ac in acs]
    vague_count = _count_vague_words(texts)
    return min(vague_count * _VAGUE_PENALTY_PER_WORD, 100.0)


def _score_linked_coverage(linked_issues: list[str], gaps: list[str]) -> float:
    """Compute linked_coverage_score (20–100)."""
    if not linked_issues:
        gaps.append("No linked issues or dependencies referenced")
        return _LINKED_FLOOR
    return min(_LINKED_FLOOR + len(linked_issues) * _LINKED_BOOST_PER_ISSUE, 100.0)


def _score_context_sufficiency(description: str, gaps: list[str]) -> float:
    """Compute context_sufficiency_score (0–100)."""
    word_count = len(description.split()) if description else 0

    if word_count == 0:
        gaps.append("Description is empty")
        return 0.0

    if word_count < _DESCRIPTION_MIN_WORDS:
        gaps.append(
            f"Description too short ({word_count} words; "
            f"minimum {_DESCRIPTION_MIN_WORDS} recommended)"
        )
        # Scale linearly from 0 → 40 as word count goes 0 → _DESCRIPTION_MIN_WORDS
        return (word_count / _DESCRIPTION_MIN_WORDS) * 40.0

    # Scale linearly from 40 → 100 as word count goes _DESCRIPTION_MIN_WORDS → _DESCRIPTION_FULL_WORDS
    overage = word_count - _DESCRIPTION_MIN_WORDS
    full_range = _DESCRIPTION_FULL_WORDS - _DESCRIPTION_MIN_WORDS
    score = 40.0 + (overage / full_range) * 60.0
    return min(score, 100.0)


def _composite_score(
    ac_completeness: float,
    ambiguity: float,
    linked_coverage: float,
    context_sufficiency: float,
) -> float:
    """Compute weighted composite ticket_quality_score (0–100)."""
    return (
        ac_completeness    * 0.40
        + (100.0 - ambiguity) * 0.25
        + linked_coverage  * 0.20
        + context_sufficiency * 0.15
    )


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def run(jira_raw: dict) -> TicketQualityOutput:
    """Score a Jira ticket for quality and extract structured fields.

    Args:
        jira_raw: dict returned by core.jira_fetcher.JiraFetcher.fetch()
                  Keys: ticket_id, summary, description, acceptance_criteria,
                        linked_issues, labels, raw_fields

    Returns:
        TicketQualityOutput with scores and gap list for Agent 3.

    Raises:
        ValueError: if jira_raw is missing mandatory fields.
    """
    ticket_id: str = jira_raw.get("ticket_id", "")
    if not ticket_id:
        raise ValueError("jira_raw is missing 'ticket_id'")

    summary: str = jira_raw.get("summary", "")
    description: str = jira_raw.get("description", "")
    raw_acs: list = jira_raw.get("acceptance_criteria", [])
    linked_issues: list[str] = jira_raw.get("linked_issues", [])
    labels: list[str] = jira_raw.get("labels", [])

    acs = _parse_ac_list(raw_acs)
    gaps: list[str] = []

    # --- Sub-scores -----------------------------------------------------------
    ac_completeness      = _score_ac_completeness(acs, gaps)
    ambiguity            = _score_ambiguity(acs)
    linked_coverage      = _score_linked_coverage(linked_issues, gaps)
    context_sufficiency  = _score_context_sufficiency(description, gaps)

    # Flag vague language in gaps (informational, not a direct score hit)
    if ambiguity > 0:
        vague_count = _count_vague_words([ac.text for ac in acs])
        gaps.append(
            f"Vague language detected ({vague_count} occurrence(s) of: "
            f"{', '.join(sorted(_VAGUE_WORDS))})"
        )

    # --- Composite score ------------------------------------------------------
    ticket_quality = _composite_score(
        ac_completeness, ambiguity, linked_coverage, context_sufficiency
    )

    return TicketQualityOutput(
        ticket_id=ticket_id,
        summary=summary,
        description=description,
        acceptance_criteria=acs,
        linked_issues=linked_issues,
        labels=labels,
        ac_completeness_score=round(ac_completeness, 2),
        ambiguity_score=round(ambiguity, 2),
        linked_coverage_score=round(linked_coverage, 2),
        context_sufficiency_score=round(context_sufficiency, 2),
        ticket_quality_score=round(ticket_quality, 2),
        gaps=gaps,
    )
