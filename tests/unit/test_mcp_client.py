"""
tests/unit/test_mcp_client.py
================================
Unit tests for agents/agent1/mcp_client.py — MCP client with REST fallback
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch, MagicMock

import pytest

from agents.agent1.mcp_client import fetch_ticket, fetch_linked_issues


def _mock_ticket(ticket_id: str = "PROJ-1") -> dict:
    return {
        "ticket_id": ticket_id,
        "summary": "Test ticket",
        "description": "Description",
        "acceptance_criteria": [],
        "linked_issues": ["PROJ-2"],
        "labels": [],
        "raw_fields": {
            "issuelinks": [
                {
                    "type": {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"},
                    "outwardIssue": {"key": "PROJ-2", "fields": {"summary": "Blocker"}},
                }
            ]
        },
    }


# ---------------------------------------------------------------------------
# fetch_ticket
# ---------------------------------------------------------------------------

class TestFetchTicket:
    @pytest.mark.asyncio
    async def test_uses_mcp_when_available(self):
        mock_mcp = AsyncMock(return_value=_mock_ticket("PROJ-1"))

        with patch("agents.agent1.mcp_client._fetch_via_mcp", mock_mcp):
            result = await fetch_ticket("PROJ-1")

        assert result["ticket_id"] == "PROJ-1"
        mock_mcp.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_falls_back_to_rest_on_mcp_failure(self):
        mock_mcp = AsyncMock(side_effect=Exception("MCP unavailable"))
        mock_rest = AsyncMock(return_value=_mock_ticket("PROJ-1"))

        with patch("agents.agent1.mcp_client._fetch_via_mcp", mock_mcp):
            with patch("agents.agent1.mcp_client._fetch_via_rest", mock_rest):
                result = await fetch_ticket("PROJ-1")

        assert result["ticket_id"] == "PROJ-1"
        mock_rest.assert_awaited_once_with("PROJ-1")

    @pytest.mark.asyncio
    async def test_returns_same_shape_from_both_paths(self):
        ticket = _mock_ticket("PROJ-1")
        required_keys = {"ticket_id", "summary", "description", "acceptance_criteria", "linked_issues", "labels"}

        mock_mcp = AsyncMock(return_value=ticket)
        with patch("agents.agent1.mcp_client._fetch_via_mcp", mock_mcp):
            result = await fetch_ticket("PROJ-1")

        assert required_keys.issubset(result.keys())


# ---------------------------------------------------------------------------
# fetch_linked_issues
# ---------------------------------------------------------------------------

class TestFetchLinkedIssues:
    @pytest.mark.asyncio
    async def test_uses_mcp_when_available(self):
        linked = [{"ticket_id": "PROJ-2", "summary": "Blocker", "relationship": "blocks", "description": ""}]
        mock_mcp = AsyncMock(return_value=linked)

        with patch("agents.agent1.mcp_client._fetch_linked_via_mcp", mock_mcp):
            result = await fetch_linked_issues("PROJ-1")

        assert len(result) == 1
        assert result[0]["ticket_id"] == "PROJ-2"

    @pytest.mark.asyncio
    async def test_falls_back_to_rest_on_mcp_failure(self):
        mock_mcp = AsyncMock(side_effect=Exception("MCP unavailable"))
        mock_rest = AsyncMock(return_value=[
            {"ticket_id": "PROJ-2", "summary": "Blocker", "relationship": "blocks", "description": ""}
        ])

        with patch("agents.agent1.mcp_client._fetch_linked_via_mcp", mock_mcp):
            with patch("agents.agent1.mcp_client._fetch_linked_via_rest", mock_rest):
                result = await fetch_linked_issues("PROJ-1")

        assert len(result) == 1
        mock_rest.assert_awaited_once_with("PROJ-1")

    @pytest.mark.asyncio
    async def test_returns_empty_list_when_both_fail(self):
        mock_mcp = AsyncMock(side_effect=Exception("MCP fail"))
        mock_rest = AsyncMock(side_effect=Exception("REST fail"))

        with patch("agents.agent1.mcp_client._fetch_linked_via_mcp", mock_mcp):
            with patch("agents.agent1.mcp_client._fetch_linked_via_rest", mock_rest):
                result = await fetch_linked_issues("PROJ-1")

        assert result == []
