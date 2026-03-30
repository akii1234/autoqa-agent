"""
tests/unit/test_jira_fetcher.py
================================
Unit tests for core/jira_fetcher.py.
All HTTP calls are mocked — no real Jira connection needed.

Run: pytest tests/unit/test_jira_fetcher.py -v
"""

from __future__ import annotations

import pytest
import httpx
from unittest.mock import AsyncMock, MagicMock, patch

from core.jira_fetcher import JiraFetcher, JiraFetchError


# ── Fixtures ──────────────────────────────────────────────────────────

SAMPLE_TICKET_RESPONSE = {
    "fields": {
        "summary": "Add CTR threshold check to payment processor",
        "description": {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [
                        {"type": "text", "text": "Acceptance Criteria\n"},
                        {"type": "text", "text": "Given a transaction above 10L\n"},
                        {"type": "text", "text": "When processed\n"},
                        {"type": "text", "text": "Then CTR flag must be raised"},
                    ],
                }
            ],
        },
        "labels": ["risk", "ctr"],
        "issuelinks": [
            {"outwardIssue": {"key": "RISK-100"}},
            {"inwardIssue": {"key": "RISK-200"}},
        ],
    }
}


@pytest.fixture
def fetcher() -> JiraFetcher:
    return JiraFetcher(base_url="https://hsbc.atlassian.net", pat="test-pat")


# ── URL parsing ────────────────────────────────────────────────────────

class TestExtractTicketId:
    def test_full_url(self):
        result = JiraFetcher._extract_ticket_id("https://hsbc.atlassian.net/browse/RISK-1234")
        assert result == "RISK-1234"

    def test_bare_id(self):
        result = JiraFetcher._extract_ticket_id("RISK-1234")
        assert result == "RISK-1234"

    def test_url_with_query_params(self):
        result = JiraFetcher._extract_ticket_id(
            "https://hsbc.atlassian.net/browse/PROJ-999?focusedCommentId=123"
        )
        assert result == "PROJ-999"

    def test_invalid_url_raises(self):
        with pytest.raises(JiraFetchError, match="Cannot extract ticket ID"):
            JiraFetcher._extract_ticket_id("https://github.com/org/repo/pull/42")


# ── ADF description parsing ────────────────────────────────────────────

class TestExtractDescription:
    def test_simple_adf(self):
        adf = {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": "Hello world"}],
                }
            ],
        }
        result = JiraFetcher._extract_description(adf)
        assert "Hello world" in result

    def test_none_returns_empty(self):
        assert JiraFetcher._extract_description(None) == ""

    def test_empty_dict_returns_empty(self):
        assert JiraFetcher._extract_description({}) == ""


# ── AC parsing ────────────────────────────────────────────────────────

class TestParseAcFromDescription:
    def test_given_when_then(self):
        desc = "Acceptance Criteria\nGiven a user\nWhen they submit\nThen success"
        items = JiraFetcher._parse_ac_from_description(desc)
        assert len(items) >= 2
        assert any("user" in i.lower() for i in items)

    def test_no_ac_section_returns_empty(self):
        desc = "Just a plain description with no AC section at all."
        items = JiraFetcher._parse_ac_from_description(desc)
        assert items == []

    def test_ac_colon_header(self):
        desc = "AC:\n- Must validate input\n- Must raise error on null"
        items = JiraFetcher._parse_ac_from_description(desc)
        assert len(items) >= 1


# ── AC scoring ────────────────────────────────────────────────────────

class TestScoreAc:
    def test_testable_given_when_then(self):
        ac = JiraFetcher._score_ac("Given a payment above 10L, when processed, then CTR flag raised")
        assert ac.is_testable is True
        assert ac.ambiguity_score < 0.5

    def test_vague_ac(self):
        ac = JiraFetcher._score_ac("Should maybe handle errors appropriately in reasonable cases")
        assert ac.ambiguity_score >= 0.5

    def test_measurable_ac(self):
        ac = JiraFetcher._score_ac("Returns HTTP 200 with transaction ID in response body")
        assert ac.is_testable is True


# ── Linked issues ─────────────────────────────────────────────────────

class TestExtractLinked:
    def test_extracts_both_directions(self):
        links = [
            {"outwardIssue": {"key": "RISK-100"}},
            {"inwardIssue": {"key": "RISK-200"}},
        ]
        result = JiraFetcher._extract_linked(links)
        assert "RISK-100" in result
        assert "RISK-200" in result

    def test_empty_links(self):
        assert JiraFetcher._extract_linked([]) == []


# ── HTTP errors ───────────────────────────────────────────────────────

class TestRaiseForStatus:
    def test_401_raises_auth_error(self):
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 401
        with pytest.raises(JiraFetchError, match="auth failed"):
            JiraFetcher._raise_for_status(resp, "RISK-1")

    def test_404_raises_not_found(self):
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 404
        with pytest.raises(JiraFetchError, match="not found"):
            JiraFetcher._raise_for_status(resp, "RISK-1")

    def test_200_does_not_raise(self):
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        JiraFetcher._raise_for_status(resp, "RISK-1")  # no exception


# ── Integration-style (mocked HTTP) ──────────────────────────────────

class TestFetchIntegration:
    @pytest.mark.asyncio
    async def test_fetch_returns_structured_dict(self, fetcher: JiraFetcher):
        mock_resp = MagicMock(spec=httpx.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = SAMPLE_TICKET_RESPONSE

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client.get = AsyncMock(return_value=mock_resp)
            mock_client_cls.return_value = mock_client

            result = await fetcher.fetch("RISK-1234")

        assert result["ticket_id"] == "RISK-1234"
        assert result["summary"] == "Add CTR threshold check to payment processor"
        assert "RISK-100" in result["linked_issues"]
        assert "risk" in result["labels"]

    @pytest.mark.asyncio
    async def test_missing_env_var_raises(self):
        with pytest.raises(JiraFetchError, match="JIRA_BASE_URL not set"):
            JiraFetcher(base_url="", pat="some-pat")
