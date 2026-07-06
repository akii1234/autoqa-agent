"""
agents/agent1/mcp_client.py
=============================
MCP client for Jira connectivity with REST fallback.

Primary path: spawns core/jira_mcp_server.py as a subprocess and calls tools via MCP.
Fallback: uses core.jira_fetcher.JiraFetcher directly when MCP is unavailable.

Callers do not need to know which path was used — the return shape is identical.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

from core.jira_fetcher import JiraFetcher, JiraFetchError

logger = logging.getLogger(__name__)

_MCP_SERVER_PATH = str(Path(__file__).resolve().parent.parent.parent / "core" / "jira_mcp_server.py")
_MCP_TIMEOUT = 5.0  # seconds before falling back to REST


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

async def fetch_ticket(ticket_url_or_id: str) -> dict:
    """Fetch a single Jira ticket. MCP primary, REST fallback."""
    try:
        return await _fetch_via_mcp("jira_fetch_ticket", {"ticket_url_or_id": ticket_url_or_id})
    except Exception:
        logger.info("MCP unavailable for fetch_ticket, falling back to REST")
        return await _fetch_via_rest(ticket_url_or_id)


async def fetch_linked_issues(ticket_url_or_id: str) -> list[dict]:
    """Fetch linked issues with relationship types. MCP primary, REST fallback."""
    try:
        return await _fetch_linked_via_mcp(ticket_url_or_id)
    except Exception:
        logger.info("MCP unavailable for fetch_linked_issues, falling back to REST")
        try:
            return await _fetch_linked_via_rest(ticket_url_or_id)
        except Exception:
            logger.warning("Both MCP and REST failed for fetch_linked_issues")
            return []


# ---------------------------------------------------------------------------
# MCP path
# ---------------------------------------------------------------------------

async def _fetch_via_mcp(tool_name: str, arguments: dict) -> dict:
    """Call an MCP tool by spawning the server as a subprocess."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    server_params = StdioServerParameters(
        command=sys.executable,
        args=[_MCP_SERVER_PATH],
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), timeout=_MCP_TIMEOUT)
            result = await asyncio.wait_for(
                session.call_tool(tool_name, arguments),
                timeout=_MCP_TIMEOUT,
            )
            text = result.content[0].text
            return json.loads(text)


async def _fetch_linked_via_mcp(ticket_url_or_id: str) -> list[dict]:
    """Fetch linked issues via MCP."""
    result = await _fetch_via_mcp(
        "jira_fetch_linked_issues",
        {"ticket_url_or_id": ticket_url_or_id},
    )
    return result


# ---------------------------------------------------------------------------
# REST fallback
# ---------------------------------------------------------------------------

async def _fetch_via_rest(ticket_url_or_id: str) -> dict:
    """Fetch ticket via JiraFetcher REST API."""
    fetcher = JiraFetcher()
    return await fetcher.fetch(ticket_url_or_id)


async def _fetch_linked_via_rest(ticket_url_or_id: str) -> list[dict]:
    """Fetch linked issues via REST — fetches each linked ID individually."""
    fetcher = JiraFetcher()
    primary = await fetcher.fetch(ticket_url_or_id)
    linked_ids = primary.get("linked_issues", [])
    raw_fields = primary.get("raw_fields", {})
    issuelinks = raw_fields.get("issuelinks", [])

    # Build relationship map from raw issuelinks
    relationship_map: dict[str, str] = {}
    for link in issuelinks:
        link_type = link.get("type", {})
        if "outwardIssue" in link:
            key = link["outwardIssue"].get("key")
            if key:
                relationship_map[key] = _normalize_relationship(link_type.get("outward", "related"))
        if "inwardIssue" in link:
            key = link["inwardIssue"].get("key")
            if key:
                relationship_map[key] = _normalize_relationship(link_type.get("inward", "related"))

    results: list[dict] = []
    for link_id in linked_ids:
        try:
            ticket_data = await fetcher.fetch(link_id)
            results.append({
                "ticket_id": link_id,
                "summary": ticket_data.get("summary", ""),
                "relationship": relationship_map.get(link_id, "related"),
                "description": ticket_data.get("description", ""),
            })
        except Exception:
            logger.warning("Failed to fetch linked issue %s via REST", link_id)

    return results


def _normalize_relationship(raw: str) -> str:
    """Normalize Jira link type names."""
    lower = raw.lower().strip()
    if "block" in lower:
        return "blocked_by" if "is blocked" in lower else "blocks"
    if "subtask" in lower or "sub-task" in lower:
        return "subtask_of"
    if "epic" in lower:
        return "epic_child"
    return "related"
