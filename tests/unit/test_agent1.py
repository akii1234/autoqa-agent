"""
tests/unit/test_agent1.py
==========================
Unit tests for agents/agent1/__init__.py — Jira Quality Checker

Run: pytest tests/unit/test_agent1.py -v
"""

from __future__ import annotations

import pytest

import agents.agent1 as agent1
from agents.agent1 import (
    _count_vague_words,
    _parse_ac_list,
    _score_ac_completeness,
    _score_ambiguity,
    _score_context_sufficiency,
    _score_linked_coverage,
    _composite_score,
)
from core.contracts import AcceptanceCriterion, TicketQualityOutput


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def _ac(text: str, testable: bool = True, ambiguity: float = 0.0) -> AcceptanceCriterion:
    return AcceptanceCriterion(text=text, is_testable=testable, ambiguity_score=ambiguity)


def _make_raw(
    ticket_id: str = "PROJ-1",
    summary: str = "Add payment processor",
    description: str = "",
    acs: list | None = None,
    linked: list[str] | None = None,
    labels: list[str] | None = None,
) -> dict:
    return {
        "ticket_id": ticket_id,
        "summary": summary,
        "description": description,
        "acceptance_criteria": acs if acs is not None else [],
        "linked_issues": linked if linked is not None else [],
        "labels": labels or [],
    }


def _long_description(n_words: int = 60) -> str:
    return " ".join(["word"] * n_words)


# ---------------------------------------------------------------------------
# _parse_ac_list
# ---------------------------------------------------------------------------

class TestParseAcList:
    def test_accepts_criterion_objects(self):
        ac = _ac("Given X when Y then Z")
        result = _parse_ac_list([ac])
        assert result == [ac]

    def test_accepts_dicts(self):
        d = {"text": "Given X when Y then Z", "is_testable": True, "ambiguity_score": 0.0}
        result = _parse_ac_list([d])
        assert isinstance(result[0], AcceptanceCriterion)
        assert result[0].text == "Given X when Y then Z"

    def test_mixed_list(self):
        ac = _ac("AC one")
        d = {"text": "AC two", "is_testable": False, "ambiguity_score": 0.5}
        result = _parse_ac_list([ac, d])
        assert len(result) == 2

    def test_empty_list(self):
        assert _parse_ac_list([]) == []


# ---------------------------------------------------------------------------
# _count_vague_words
# ---------------------------------------------------------------------------

class TestCountVagueWords:
    def test_single_vague_word(self):
        assert _count_vague_words(["The system should respond"]) == 1

    def test_multiple_vague_words(self):
        assert _count_vague_words(["maybe it might work"]) == 2

    def test_case_insensitive(self):
        assert _count_vague_words(["SHOULD be appropriate"]) == 2

    def test_no_vague_words(self):
        assert _count_vague_words(["Given X when Y then Z"]) == 0

    def test_multiple_texts(self):
        assert _count_vague_words(["should work", "might fail"]) == 2

    def test_word_boundary_respected(self):
        # "shouldered" should NOT match "should"
        assert _count_vague_words(["shouldered the responsibility"]) == 0


# ---------------------------------------------------------------------------
# _score_ac_completeness
# ---------------------------------------------------------------------------

class TestScoreAcCompleteness:
    def test_empty_acs_returns_zero_and_gap(self):
        gaps: list[str] = []
        score = _score_ac_completeness([], gaps)
        assert score == 0.0
        assert any("No acceptance criteria" in g for g in gaps)

    def test_all_testable_returns_100(self):
        acs = [_ac("Given X when Y then Z"), _ac("When error then message shown")]
        gaps: list[str] = []
        score = _score_ac_completeness(acs, gaps)
        assert score == 100.0
        assert gaps == []

    def test_one_untestable_deducts_15(self):
        acs = [_ac("It should work", testable=False)]
        gaps: list[str] = []
        score = _score_ac_completeness(acs, gaps)
        assert score == pytest.approx(85.0)
        assert len(gaps) == 1

    def test_multiple_untestable_deducts_cumulatively(self):
        acs = [
            _ac("Maybe it works", testable=False),
            _ac("Might be ok", testable=False),
            _ac("Given X then Y", testable=True),
        ]
        gaps: list[str] = []
        score = _score_ac_completeness(acs, gaps)
        assert score == pytest.approx(70.0)

    def test_score_floored_at_zero(self):
        # 8 untestable ACs → would be 100 - 8*15 = -20 → clamp to 0
        acs = [_ac(f"AC {i}", testable=False) for i in range(8)]
        gaps: list[str] = []
        score = _score_ac_completeness(acs, gaps)
        assert score == 0.0

    def test_gap_text_contains_ac_snippet(self):
        acs = [_ac("It should be appropriate for users", testable=False)]
        gaps: list[str] = []
        _score_ac_completeness(acs, gaps)
        assert any("It should be appropriate" in g for g in gaps)


# ---------------------------------------------------------------------------
# _score_ambiguity
# ---------------------------------------------------------------------------

class TestScoreAmbiguity:
    def test_no_vague_words_returns_zero(self):
        acs = [_ac("Given X when Y then Z returns 200")]
        assert _score_ambiguity(acs) == 0.0

    def test_one_vague_word_returns_15(self):
        acs = [_ac("The response should be fast")]
        assert _score_ambiguity(acs) == pytest.approx(15.0)

    def test_two_vague_words_returns_30(self):
        acs = [_ac("maybe it might fail")]
        assert _score_ambiguity(acs) == pytest.approx(30.0)

    def test_capped_at_100(self):
        # 7+ vague words → 7*15 = 105 → capped at 100
        acs = [_ac(" ".join(["should"] * 8))]
        assert _score_ambiguity(acs) == pytest.approx(100.0)

    def test_multiple_acs_aggregated(self):
        acs = [
            _ac("should work"),  # 1 vague
            _ac("might fail"),   # 1 vague
        ]
        assert _score_ambiguity(acs) == pytest.approx(30.0)

    def test_empty_acs_returns_zero(self):
        assert _score_ambiguity([]) == 0.0


# ---------------------------------------------------------------------------
# _score_linked_coverage
# ---------------------------------------------------------------------------

class TestScoreLinkedCoverage:
    def test_no_links_returns_floor_20(self):
        gaps: list[str] = []
        score = _score_linked_coverage([], gaps)
        assert score == pytest.approx(20.0)
        assert any("linked issues" in g.lower() for g in gaps)

    def test_one_link_returns_40(self):
        assert _score_linked_coverage(["PROJ-2"], []) == pytest.approx(40.0)

    def test_two_links_returns_60(self):
        assert _score_linked_coverage(["PROJ-2", "PROJ-3"], []) == pytest.approx(60.0)

    def test_four_links_returns_100(self):
        links = [f"PROJ-{i}" for i in range(4)]
        assert _score_linked_coverage(links, []) == pytest.approx(100.0)

    def test_many_links_capped_at_100(self):
        links = [f"PROJ-{i}" for i in range(20)]
        assert _score_linked_coverage(links, []) == pytest.approx(100.0)


# ---------------------------------------------------------------------------
# _score_context_sufficiency
# ---------------------------------------------------------------------------

class TestScoreContextSufficiency:
    def test_empty_description_returns_zero(self):
        gaps: list[str] = []
        assert _score_context_sufficiency("", gaps) == 0.0
        assert any("empty" in g.lower() for g in gaps)

    def test_short_description_capped_at_40(self):
        # 25 words → 25/50 * 40 = 20
        desc = " ".join(["word"] * 25)
        gaps: list[str] = []
        score = _score_context_sufficiency(desc, gaps)
        assert score == pytest.approx(20.0)
        assert any("short" in g.lower() for g in gaps)

    def test_exactly_50_words_scores_40(self):
        desc = " ".join(["word"] * 50)
        score = _score_context_sufficiency(desc, [])
        assert score == pytest.approx(40.0)

    def test_200_words_scores_100(self):
        desc = " ".join(["word"] * 200)
        score = _score_context_sufficiency(desc, [])
        assert score == pytest.approx(100.0)

    def test_250_words_capped_at_100(self):
        desc = " ".join(["word"] * 250)
        score = _score_context_sufficiency(desc, [])
        assert score == pytest.approx(100.0)

    def test_125_words_scores_70(self):
        # 40 + (75/150)*60 = 40 + 30 = 70
        desc = " ".join(["word"] * 125)
        score = _score_context_sufficiency(desc, [])
        assert score == pytest.approx(70.0)


# ---------------------------------------------------------------------------
# _composite_score
# ---------------------------------------------------------------------------

class TestCompositeScore:
    def test_perfect_scores(self):
        score = _composite_score(100, 0, 100, 100)
        # (100*0.40) + (100*0.25) + (100*0.20) + (100*0.15) = 100
        assert score == pytest.approx(100.0)

    def test_all_zeros(self):
        # ac=0, ambiguity=100, linked=0, context=0
        score = _composite_score(0, 100, 0, 0)
        # (0*0.40) + (0*0.25) + (0*0.20) + (0*0.15) = 0
        assert score == pytest.approx(0.0)

    def test_weights_sum_to_one(self):
        # Set each component to 100 and ambiguity to 0 → should equal 100
        score = _composite_score(100, 0, 100, 100)
        assert score == pytest.approx(100.0)

    def test_formula_example(self):
        # ac=80, ambiguity=30, linked=60, context=50
        # 80*0.40 + 70*0.25 + 60*0.20 + 50*0.15
        # = 32 + 17.5 + 12 + 7.5 = 69.0
        score = _composite_score(80, 30, 60, 50)
        assert score == pytest.approx(69.0)


# ---------------------------------------------------------------------------
# run() — integration tests
# ---------------------------------------------------------------------------

class TestRunIntegration:
    @pytest.mark.asyncio
    async def test_missing_ticket_id_raises(self):
        with pytest.raises(ValueError, match="ticket_id"):
            await agent1.run({"ticket_id": ""})

    @pytest.mark.asyncio
    async def test_returns_ticket_quality_output(self):
        raw = _make_raw(
            description=_long_description(80),
            acs=[_ac("Given X when Y then Z returns 200")],
            linked=["PROJ-2"],
        )
        result = await agent1.run(raw)
        assert isinstance(result, TicketQualityOutput)

    @pytest.mark.asyncio
    async def test_ticket_id_and_summary_preserved(self):
        raw = _make_raw(ticket_id="RISK-42", summary="Risk engine refactor")
        result = await agent1.run(raw)
        assert result.ticket_id == "RISK-42"
        assert result.summary == "Risk engine refactor"

    @pytest.mark.asyncio
    async def test_empty_acs_gap_and_zero_score(self):
        raw = _make_raw(description=_long_description(80))
        result = await agent1.run(raw)
        assert result.ac_completeness_score == 0.0
        assert any("No acceptance criteria" in g for g in result.gaps)

    @pytest.mark.asyncio
    async def test_no_linked_issues_gap_and_floor_score(self):
        raw = _make_raw(
            description=_long_description(80),
            acs=[_ac("Given X when Y then Z")],
            linked=[],
        )
        result = await agent1.run(raw)
        assert result.linked_coverage_score == pytest.approx(20.0)
        assert any("linked issues" in g.lower() for g in result.gaps)

    @pytest.mark.asyncio
    async def test_short_description_caps_context_score(self):
        raw = _make_raw(description=_long_description(30))
        result = await agent1.run(raw)
        assert result.context_sufficiency_score <= 40.0
        assert any("short" in g.lower() or "50" in g for g in result.gaps)

    @pytest.mark.asyncio
    async def test_vague_words_increase_ambiguity_score(self):
        raw = _make_raw(
            description=_long_description(80),
            acs=[_ac("The API should respond with an appropriate status code")],
        )
        result = await agent1.run(raw)
        # "should" + "appropriate" = 2 vague words → 30
        assert result.ambiguity_score == pytest.approx(30.0)

    @pytest.mark.asyncio
    async def test_vague_language_gap_added_when_ambiguity_nonzero(self):
        raw = _make_raw(
            acs=[_ac("maybe it should work")]
        )
        result = await agent1.run(raw)
        assert any("Vague language" in g for g in result.gaps)

    @pytest.mark.asyncio
    async def test_no_vague_gap_when_clean(self):
        raw = _make_raw(
            description=_long_description(80),
            acs=[_ac("Given valid input when processed then response is 200")],
        )
        result = await agent1.run(raw)
        assert not any("Vague language" in g for g in result.gaps)

    @pytest.mark.asyncio
    async def test_ticket_quality_score_in_range(self):
        raw = _make_raw(
            description=_long_description(100),
            acs=[_ac("Given X when Y then Z")],
            linked=["PROJ-2"],
        )
        result = await agent1.run(raw)
        assert 0.0 <= result.ticket_quality_score <= 100.0

    @pytest.mark.asyncio
    async def test_high_quality_ticket_scores_above_70(self):
        acs = [
            _ac("Given a valid payment when submitted then a receipt is returned"),
            _ac("Given an invalid amount when submitted then 422 is returned"),
        ]
        raw = _make_raw(
            description=_long_description(150),
            acs=acs,
            linked=["PROJ-10", "PROJ-11"],
        )
        result = await agent1.run(raw)
        assert result.ticket_quality_score > 70.0

    @pytest.mark.asyncio
    async def test_poor_quality_ticket_scores_below_50(self):
        # No ACs, short description, no links
        raw = _make_raw(description="Fix the bug")
        result = await agent1.run(raw)
        assert result.ticket_quality_score < 50.0

    @pytest.mark.asyncio
    async def test_acceptance_criteria_preserved_in_output(self):
        acs = [_ac("Given X when Y then Z", testable=True)]
        raw = _make_raw(acs=acs)
        result = await agent1.run(raw)
        assert len(result.acceptance_criteria) == 1
        assert result.acceptance_criteria[0].text == "Given X when Y then Z"

    @pytest.mark.asyncio
    async def test_ac_dicts_accepted(self):
        acs = [{"text": "Given X when Y then Z", "is_testable": True, "ambiguity_score": 0.0}]
        raw = _make_raw(acs=acs)
        result = await agent1.run(raw)
        assert len(result.acceptance_criteria) == 1

    @pytest.mark.asyncio
    async def test_labels_preserved(self):
        raw = _make_raw(labels=["backend", "risk-engine"])
        result = await agent1.run(raw)
        assert result.labels == ["backend", "risk-engine"]

    @pytest.mark.asyncio
    async def test_scores_are_rounded_to_2dp(self):
        raw = _make_raw(
            description=_long_description(80),
            acs=[_ac("Given X when Y then Z")],
            linked=["A"],
        )
        result = await agent1.run(raw)
        for field in [
            result.ac_completeness_score,
            result.ambiguity_score,
            result.linked_coverage_score,
            result.context_sufficiency_score,
            result.ticket_quality_score,
        ]:
            assert field == round(field, 2)
