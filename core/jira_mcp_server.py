"""
core/jira_mcp_server.py
========================
MCP server that wraps core/jira_fetcher.py and exposes Jira tools.

Tools:
  - jira_fetch_ticket: Fetch a single ticket by ID or URL
  - jira_fetch_linked_issues: Fetch linked issues with relationship types
  - jira_search: JQL search returning ticket summaries

Transport: stdio (standard for local MCP servers)
Auth: reads JIRA_BASE_URL and JIRA_PAT from environment

Usage:
    python -m core.jira_mcp_server
"""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

from core.jira_fetcher import JiraFetcher

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Fetcher singleton
# ---------------------------------------------------------------------------

_fetcher: JiraFetcher | None = None


def _get_fetcher() -> JiraFetcher:
    global _fetcher
    if _fetcher is None:
        _fetcher = JiraFetcher()
    return _fetcher


# ---------------------------------------------------------------------------
# Tool handlers (exposed for testing)
# ---------------------------------------------------------------------------

async def _fetch_ticket_handler(ticket_url_or_id: str) -> dict:
    """Fetch a single Jira ticket. Returns structured dict."""
    fetcher = _get_fetcher()
    return await fetcher.fetch(ticket_url_or_id)


async def _fetch_linked_issues_handler(ticket_url_or_id: str) -> list[dict]:
    """Fetch all linked issues for a ticket with relationship types.

    Walks issuelinks (inward + outward) and parent epic.
    Depth limit: 1 (direct links only).
    """
    fetcher = _get_fetcher()
    primary = await fetcher.fetch(ticket_url_or_id)
    raw_fields = primary.get("raw_fields", {})
    issuelinks = raw_fields.get("issuelinks", [])
    parent = raw_fields.get("parent")

    linked: list[dict] = []

    # Walk issuelinks
    for link in issuelinks:
        link_type = link.get("type", {})

        if "outwardIssue" in link:
            issue = link["outwardIssue"]
            key = issue.get("key")
            relationship = link_type.get("outward", "related")
            if key:
                try:
                    ticket_data = await fetcher.fetch(key)
                    linked.append({
                        "ticket_id": key,
                        "summary": ticket_data.get("summary", ""),
                        "relationship": _normalize_relationship(relationship),
                        "description": ticket_data.get("description", ""),
                    })
                except Exception:
                    logger.warning("Failed to fetch linked issue %s", key)

        if "inwardIssue" in link:
            issue = link["inwardIssue"]
            key = issue.get("key")
            relationship = link_type.get("inward", "related")
            if key:
                try:
                    ticket_data = await fetcher.fetch(key)
                    linked.append({
                        "ticket_id": key,
                        "summary": ticket_data.get("summary", ""),
                        "relationship": _normalize_relationship(relationship),
                        "description": ticket_data.get("description", ""),
                    })
                except Exception:
                    logger.warning("Failed to fetch linked issue %s", key)

    # Epic parent
    if parent and parent.get("key"):
        epic_key = parent["key"]
        try:
            epic_data = await fetcher.fetch(epic_key)
            linked.append({
                "ticket_id": epic_key,
                "summary": epic_data.get("summary", ""),
                "relationship": "epic_child",
                "description": epic_data.get("description", ""),
            })
        except Exception:
            logger.warning("Failed to fetch epic parent %s", epic_key)

    return linked


async def _search_handler(jql: str) -> list[dict]:
    """Execute a JQL search and return ticket summaries."""
    if not jql:
        return []

    fetcher = _get_fetcher()
    url = f"{fetcher.base_url}/rest/api/3/search"
    params = {"jql": jql, "fields": "summary", "maxResults": 50}

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(url, headers=fetcher._headers, params=params)

    if resp.status_code >= 400:
        logger.error("JQL search failed: %s", resp.text[:200])
        return []

    issues = resp.json().get("issues", [])
    return [
        {"ticket_id": issue["key"], "summary": issue.get("fields", {}).get("summary", "")}
        for issue in issues
    ]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalize_relationship(raw: str) -> str:
    """Normalize Jira link type names to a consistent set."""
    lower = raw.lower().strip()
    if "block" in lower:
        if "is blocked" in lower:
            return "blocked_by"
        return "blocks"
    if "subtask" in lower or "sub-task" in lower:
        return "subtask_of"
    if "epic" in lower:
        return "epic_child"
    return "related"


# ---------------------------------------------------------------------------
# MCP Server
# ---------------------------------------------------------------------------

def create_server() -> Server:
    """Create and configure the MCP server with Jira tools."""
    server = Server("jira-mcp-server")

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return [
            Tool(
                name="jira_fetch_ticket",
                description="Fetch a single Jira ticket by ID or URL",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "ticket_url_or_id": {
                            "type": "string",
                            "description": "Jira ticket ID (e.g. PROJ-1234) or full URL",
                        }
                    },
                    "required": ["ticket_url_or_id"],
                },
            ),
            Tool(
                name="jira_fetch_linked_issues",
                description="Fetch all linked issues for a ticket with relationship types",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "ticket_url_or_id": {
                            "type": "string",
                            "description": "Jira ticket ID or URL to fetch links for",
                        }
                    },
                    "required": ["ticket_url_or_id"],
                },
            ),
            Tool(
                name="jira_search",
                description="Search Jira with JQL query",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "jql": {
                            "type": "string",
                            "description": "JQL query string",
                        }
                    },
                    "required": ["jql"],
                },
            ),
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict) -> list[TextContent]:
        if name == "jira_fetch_ticket":
            result = await _fetch_ticket_handler(arguments["ticket_url_or_id"])
            return [TextContent(type="text", text=json.dumps(result, default=str))]
        elif name == "jira_fetch_linked_issues":
            result = await _fetch_linked_issues_handler(arguments["ticket_url_or_id"])
            return [TextContent(type="text", text=json.dumps(result, default=str))]
        elif name == "jira_search":
            result = await _search_handler(arguments["jql"])
            return [TextContent(type="text", text=json.dumps(result, default=str))]
        else:
            raise ValueError(f"Unknown tool: {name}")

    return server


# ---------------------------------------------------------------------------
# Main — run as stdio server
# ---------------------------------------------------------------------------

async def _main() -> None:
    server = create_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(_main())
