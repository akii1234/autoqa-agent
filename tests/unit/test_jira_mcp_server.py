"""
tests/unit/test_jira_mcp_server.py
====================================
Unit tests for core/jira_mcp_server.py — MCP server wrapping JiraFetcher
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch, MagicMock

import pytest

from core.jira_mcp_server import (
    _fetch_ticket_handler,
    _fetch_linked_issues_handler,
    _search_handler,
    create_server,
)
from core.contracts import AcceptanceCriterion


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _mock_ticket(ticket_id: str = "PROJ-1", summary: str = "Test ticket") -> dict:
    return {
        "ticket_id": ticket_id,
        "summary": summary,
        "description": "Test description with enough words to pass validation",
        "acceptance_criteria": [
            AcceptanceCriterion(text="Given X when Y then Z", is_testable=True, ambiguity_score=0.0)
        ],
        "linked_issues": ["PROJ-2", "PROJ-3"],
        "labels": ["backend"],
        "raw_fields": {
            "issuelinks": [
                {
                    "type": {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"},
                    "outwardIssue": {"key": "PROJ-2", "fields": {"summary": "Blocker ticket"}},
                },
                {
                    "type": {"name": "Relates", "inward": "relates to", "outward": "relates to"},
                    "inwardIssue": {"key": "PROJ-3", "fields": {"summary": "Related ticket"}},
                },
            ],
            "parent": {"key": "PROJ-EPIC-1", "fields": {"summary": "Epic summary", "description": None}},
        },
    }


def _mock_linked_ticket(ticket_id: str, summary: str = "Linked ticket") -> dict:
    return {
        "ticket_id": ticket_id,
        "summary": summary,
        "description": "Linked ticket description",
        "acceptance_criteria": [],
        "linked_issues": [],
        "labels": [],
        "raw_fields": {},
    }


# ---------------------------------------------------------------------------
# create_server
# ---------------------------------------------------------------------------

class TestCreateServer:
    def test_returns_server_instance(self):
        server = create_server()
        assert server is not None
        assert server.name == "jira-mcp-server"


# ---------------------------------------------------------------------------
# _fetch_ticket_handler
# ---------------------------------------------------------------------------

class TestFetchTicketHandler:
    @pytest.mark.asyncio
    async def test_returns_ticket_dict(self):
        mock_fetcher = AsyncMock()
        mock_fetcher.fetch.return_value = _mock_ticket("PROJ-1")

        with patch("core.jira_mcp_server._get_fetcher", return_value=mock_fetcher):
            result = await _fetch_ticket_handler("PROJ-1")

        assert result["ticket_id"] == "PROJ-1"
        mock_fetcher.fetch.assert_awaited_once_with("PROJ-1")

    @pytest.mark.asyncio
    async def test_accepts_url(self):
        mock_fetcher = AsyncMock()
        mock_fetcher.fetch.return_value = _mock_ticket("RISK-42")

        with patch("core.jira_mcp_server._get_fetcher", return_value=mock_fetcher):
            result = await _fetch_ticket_handler("https://org.atlassian.net/browse/RISK-42")

        mock_fetcher.fetch.assert_awaited_once_with("https://org.atlassian.net/browse/RISK-42")

    @pytest.mark.asyncio
    async def test_propagates_fetch_error(self):
        mock_fetcher = AsyncMock()
        mock_fetcher.fetch.side_effect = Exception("API error")

        with patch("core.jira_mcp_server._get_fetcher", return_value=mock_fetcher):
            with pytest.raises(Exception, match="API error"):
                await _fetch_ticket_handler("BAD-1")


# ---------------------------------------------------------------------------
# _fetch_linked_issues_handler
# ---------------------------------------------------------------------------

class TestFetchLinkedIssuesHandler:
    @pytest.mark.asyncio
    async def test_returns_linked_issues_with_relationships(self):
        primary = _mock_ticket("PROJ-1")
        mock_fetcher = AsyncMock()
        mock_fetcher.fetch.side_effect = [
            primary,
            _mock_linked_ticket("PROJ-2", "Blocker ticket"),
            _mock_linked_ticket("PROJ-3", "Related ticket"),
            _mock_linked_ticket("PROJ-EPIC-1", "Epic summary"),
        ]

        with patch("core.jira_mcp_server._get_fetcher", return_value=mock_fetcher):
            result = await _fetch_linked_issues_handler("PROJ-1")

        assert len(result) >= 2
        relationships = {item["relationship"] for item in result}
        ticket_ids = {item["ticket_id"] for item in result}
        assert "PROJ-2" in ticket_ids
        assert "PROJ-3" in ticket_ids

    @pytest.mark.asyncio
    async def test_includes_epic_parent(self):
        primary = _mock_ticket("PROJ-1")
        mock_fetcher = AsyncMock()
        mock_fetcher.fetch.side_effect = [
            primary,
            _mock_linked_ticket("PROJ-2"),
            _mock_linked_ticket("PROJ-3"),
            _mock_linked_ticket("PROJ-EPIC-1", "Epic summary"),
        ]

        with patch("core.jira_mcp_server._get_fetcher", return_value=mock_fetcher):
            result = await _fetch_linked_issues_handler("PROJ-1")

        epic_entries = [r for r in result if r["relationship"] == "epic_child"]
        assert len(epic_entries) == 1
        assert epic_entries[0]["ticket_id"] == "PROJ-EPIC-1"

    @pytest.mark.asyncio
    async def test_empty_when_no_links(self):
        primary = {
            "ticket_id": "PROJ-1",
            "summary": "Solo ticket",
            "description": "",
            "acceptance_criteria": [],
            "linked_issues": [],
            "labels": [],
            "raw_fields": {"issuelinks": []},
        }
        mock_fetcher = AsyncMock()
        mock_fetcher.fetch.return_value = primary

        with patch("core.jira_mcp_server._get_fetcher", return_value=mock_fetcher):
            result = await _fetch_linked_issues_handler("PROJ-1")

        assert result == []

    @pytest.mark.asyncio
    async def test_skips_failed_linked_fetch(self):
        primary = _mock_ticket("PROJ-1")
        mock_fetcher = AsyncMock()
        mock_fetcher.fetch.side_effect = [
            primary,
            Exception("PROJ-2 not found"),
            _mock_linked_ticket("PROJ-3", "Related ticket"),
            _mock_linked_ticket("PROJ-EPIC-1", "Epic"),
        ]

        with patch("core.jira_mcp_server._get_fetcher", return_value=mock_fetcher):
            result = await _fetch_linked_issues_handler("PROJ-1")

        ticket_ids = {item["ticket_id"] for item in result}
        assert "PROJ-2" not in ticket_ids
        assert "PROJ-3" in ticket_ids


# ---------------------------------------------------------------------------
# _search_handler
# ---------------------------------------------------------------------------

class TestSearchHandler:
    @pytest.mark.asyncio
    async def test_returns_search_results(self):
        mock_fetcher = AsyncMock()
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "issues": [
                {"key": "PROJ-1", "fields": {"summary": "First"}},
                {"key": "PROJ-2", "fields": {"summary": "Second"}},
            ]
        }
        mock_fetcher._headers = {"Authorization": "Bearer test"}
        mock_fetcher.base_url = "https://org.atlassian.net"

        with patch("core.jira_mcp_server._get_fetcher", return_value=mock_fetcher):
            with patch("httpx.AsyncClient") as mock_client_cls:
                mock_client = AsyncMock()
                mock_client.get.return_value = mock_response
                mock_client.__aenter__ = AsyncMock(return_value=mock_client)
                mock_client.__aexit__ = AsyncMock(return_value=False)
                mock_client_cls.return_value = mock_client

                result = await _search_handler("project = PROJ ORDER BY created")

        assert len(result) == 2
        assert result[0]["ticket_id"] == "PROJ-1"

    @pytest.mark.asyncio
    async def test_empty_jql_returns_empty(self):
        result = await _search_handler("")
        assert result == []
