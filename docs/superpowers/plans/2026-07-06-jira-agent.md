# Jira Agent Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enhance Agent 1 into a full Jira Agent with MCP connectivity, structured requirement extraction, and traceability matrix — while preserving all 642 existing tests.

**Architecture:** Standalone MCP server (`core/jira_mcp_server.py`) wraps `jira_fetcher.py` and exposes Jira tools via stdio transport. Agent 1 gains three new submodules: `mcp_client.py` (MCP-first with REST fallback), `requirement_extractor.py` (heuristic requirement parsing), and `traceability.py` (AC-to-source-field mapping). New pydantic models are added to `contracts.py` with optional fields so downstream agents are unaffected.

**Tech Stack:** `mcp[server]` (MCP SDK), `pydantic` (models), `httpx` (existing), `pytest` + `pytest-asyncio` (testing)

## Global Constraints

- All agents communicate via pydantic models from `core/contracts.py` — never raw dicts
- Never modify `core/jira_fetcher.py` — it is the REST fallback, used as-is
- Never modify existing test files — add new ones only
- All new `TicketQualityOutput` fields must be optional (`None` default) so 642 existing tests pass unchanged
- Never make external HTTP calls except to Jira API and GitHub API
- ABCD Bank is fictional — never use real org names
- Report is a Traceability report — never "SOX report"
- `mcp` dependency goes in main `dependencies`, not optional extras
- The `run()` signature on Agent 1 changes from `run(jira_raw: dict)` to `run(ticket_url_or_id: str)` — `autoqa/run.py` must be updated to match

---

### Task 1: Add New Pydantic Models to `core/contracts.py`

**Files:**
- Modify: `core/contracts.py` (add models after `TicketQualityOutput`, add fields to `TicketQualityOutput`)
- Test: `tests/unit/test_contracts_jira_agent.py`

**Interfaces:**
- Consumes: nothing — this is the foundation
- Produces: `Requirement`, `StructuredRequirements`, `LinkedIssueContext`, `TraceabilityEntry`, `CoverageSummary`, `TraceabilityMatrix` — used by Tasks 3, 4, 5

- [ ] **Step 1: Write the failing test**

Create `tests/unit/test_contracts_jira_agent.py`:

```python
"""
tests/unit/test_contracts_jira_agent.py
========================================
Tests for new Jira Agent pydantic models in core/contracts.py
"""

from __future__ import annotations

import pytest

from core.contracts import (
    Requirement,
    StructuredRequirements,
    LinkedIssueContext,
    TraceabilityEntry,
    CoverageSummary,
    TraceabilityMatrix,
    TicketQualityOutput,
    AcceptanceCriterion,
)


class TestRequirement:
    def test_create_minimal(self):
        r = Requirement(
            id="REQ-001",
            text="System must validate input",
            source_field="description",
            source_ticket="PROJ-1",
            category="functional",
            linked_acs=[],
        )
        assert r.id == "REQ-001"
        assert r.category == "functional"

    def test_linked_acs_populated(self):
        r = Requirement(
            id="REQ-002",
            text="Given valid input when submitted then 200",
            source_field="acceptance_criteria",
            source_ticket="PROJ-1",
            category="functional",
            linked_acs=["Given valid input when submitted then 200"],
        )
        assert len(r.linked_acs) == 1


class TestStructuredRequirements:
    def test_create_with_requirements(self):
        req = Requirement(
            id="REQ-001",
            text="Must authenticate",
            source_field="description",
            source_ticket="PROJ-1",
            category="functional",
            linked_acs=[],
        )
        sr = StructuredRequirements(
            ticket_id="PROJ-1",
            requirements=[req],
            epic_context=None,
            dependency_requirements=[],
            total_requirements=1,
        )
        assert sr.total_requirements == 1
        assert sr.epic_context is None

    def test_with_epic_context(self):
        sr = StructuredRequirements(
            ticket_id="PROJ-1",
            requirements=[],
            epic_context="Payment processing epic",
            dependency_requirements=[],
            total_requirements=0,
        )
        assert sr.epic_context == "Payment processing epic"


class TestLinkedIssueContext:
    def test_create(self):
        lic = LinkedIssueContext(
            ticket_id="PROJ-2",
            summary="Auth service refactor",
            relationship="blocks",
            description="Refactoring the auth service",
        )
        assert lic.relationship == "blocks"


class TestTraceabilityEntry:
    def test_covered_entry(self):
        entry = TraceabilityEntry(
            requirement_id="REQ-001",
            source_ticket="PROJ-1",
            source_field="description",
            source_text="System must validate input",
            ac_text="Given invalid input when submitted then 400 returned",
            ac_testable=True,
            coverage_status="covered",
        )
        assert entry.coverage_status == "covered"
        assert entry.ac_testable is True

    def test_uncovered_entry(self):
        entry = TraceabilityEntry(
            requirement_id="REQ-002",
            source_ticket="PROJ-1",
            source_field="linked:PROJ-2",
            source_text="Depends on auth service",
            ac_text=None,
            ac_testable=False,
            coverage_status="uncovered",
        )
        assert entry.ac_text is None
        assert entry.coverage_status == "uncovered"


class TestCoverageSummary:
    def test_full_coverage(self):
        cs = CoverageSummary(
            total_requirements=3,
            covered=3,
            partial=0,
            uncovered=0,
            coverage_percent=100.0,
        )
        assert cs.coverage_percent == 100.0

    def test_partial_coverage(self):
        cs = CoverageSummary(
            total_requirements=4,
            covered=2,
            partial=1,
            uncovered=1,
            coverage_percent=50.0,
        )
        assert cs.uncovered == 1


class TestTraceabilityMatrix:
    def test_create(self):
        entry = TraceabilityEntry(
            requirement_id="REQ-001",
            source_ticket="PROJ-1",
            source_field="description",
            source_text="Must validate",
            ac_text="Given X then Y",
            ac_testable=True,
            coverage_status="covered",
        )
        summary = CoverageSummary(
            total_requirements=1, covered=1, partial=0, uncovered=0, coverage_percent=100.0
        )
        matrix = TraceabilityMatrix(
            ticket_id="PROJ-1", entries=[entry], coverage_summary=summary
        )
        assert matrix.ticket_id == "PROJ-1"
        assert len(matrix.entries) == 1


class TestTicketQualityOutputNewFields:
    def test_new_fields_default_to_none(self):
        """Existing construction pattern still works — new fields are optional."""
        tqo = TicketQualityOutput(
            ticket_id="PROJ-1",
            summary="Test",
            description="Test description",
            acceptance_criteria=[],
            linked_issues=[],
            labels=[],
            ac_completeness_score=80.0,
            ambiguity_score=10.0,
            linked_coverage_score=60.0,
            context_sufficiency_score=50.0,
            ticket_quality_score=70.0,
            gaps=[],
        )
        assert tqo.structured_requirements is None
        assert tqo.traceability_matrix is None
        assert tqo.linked_issue_context is None

    def test_new_fields_can_be_set(self):
        req = Requirement(
            id="REQ-001",
            text="Must auth",
            source_field="description",
            source_ticket="PROJ-1",
            category="functional",
            linked_acs=[],
        )
        sr = StructuredRequirements(
            ticket_id="PROJ-1",
            requirements=[req],
            epic_context=None,
            dependency_requirements=[],
            total_requirements=1,
        )
        lic = LinkedIssueContext(
            ticket_id="PROJ-2",
            summary="Blocker",
            relationship="blocks",
            description="Blocks this",
        )
        tqo = TicketQualityOutput(
            ticket_id="PROJ-1",
            summary="Test",
            description="Test description",
            acceptance_criteria=[],
            linked_issues=[],
            labels=[],
            ac_completeness_score=80.0,
            ambiguity_score=10.0,
            linked_coverage_score=60.0,
            context_sufficiency_score=50.0,
            ticket_quality_score=70.0,
            gaps=[],
            structured_requirements=sr,
            linked_issue_context=[lic],
        )
        assert tqo.structured_requirements.total_requirements == 1
        assert len(tqo.linked_issue_context) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/test_contracts_jira_agent.py -v`
Expected: FAIL with `ImportError` — `Requirement`, `StructuredRequirements`, etc. not defined yet

- [ ] **Step 3: Write minimal implementation**

Add these models to `core/contracts.py` — insert after the `TicketQualityOutput` class (around line 98), before the Agent 2 section:

```python
class Requirement(BaseModel):
    """A structured requirement extracted from a Jira ticket."""
    id: str                                # e.g. "REQ-001"
    text: str                              # normalized requirement statement
    source_field: str                      # "description" | "acceptance_criteria" | "linked:{ticket_id}"
    source_ticket: str                     # ticket ID it originated from
    category: str                          # "functional" | "non_functional" | "constraint" | "dependency"
    linked_acs: list[str] = Field(default_factory=list)


class StructuredRequirements(BaseModel):
    """Output of requirement extraction — structured view of a Jira ticket."""
    ticket_id: str
    requirements: list[Requirement]
    epic_context: str | None = None
    dependency_requirements: list[Requirement] = Field(default_factory=list)
    total_requirements: int


class LinkedIssueContext(BaseModel):
    """Context from a linked Jira issue."""
    ticket_id: str
    summary: str
    relationship: str                      # "blocks" | "blocked_by" | "subtask_of" | "epic_child" | "related"
    description: str


class TraceabilityEntry(BaseModel):
    """One row in the traceability matrix."""
    requirement_id: str
    source_ticket: str
    source_field: str
    source_text: str
    ac_text: str | None = None
    ac_testable: bool = False
    coverage_status: str                   # "covered" | "partial" | "uncovered"


class CoverageSummary(BaseModel):
    """Aggregate coverage stats for the traceability matrix."""
    total_requirements: int
    covered: int
    partial: int
    uncovered: int
    coverage_percent: float


class TraceabilityMatrix(BaseModel):
    """Full traceability matrix mapping requirements to ACs."""
    ticket_id: str
    entries: list[TraceabilityEntry]
    coverage_summary: CoverageSummary
```

Then add three optional fields to `TicketQualityOutput`:

```python
class TicketQualityOutput(BaseModel):
    # ... all existing fields ...

    # Jira Agent enhancements (optional — None when running legacy path)
    structured_requirements: StructuredRequirements | None = None
    traceability_matrix: TraceabilityMatrix | None = None
    linked_issue_context: list[LinkedIssueContext] | None = None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/unit/test_contracts_jira_agent.py -v`
Expected: All PASS

- [ ] **Step 5: Verify existing tests still pass**

Run: `pytest tests/unit/test_agent1.py -v`
Expected: All 53 tests PASS (new optional fields don't break anything)

- [ ] **Step 6: Commit**

```bash
git add core/contracts.py tests/unit/test_contracts_jira_agent.py
git commit -m "feat(contracts): add Jira Agent models — Requirement, TraceabilityMatrix, LinkedIssueContext"
```

---

### Task 2: MCP Server — `core/jira_mcp_server.py`

**Files:**
- Create: `core/jira_mcp_server.py`
- Modify: `pyproject.toml` (add `mcp` dependency)
- Test: `tests/unit/test_jira_mcp_server.py`

**Interfaces:**
- Consumes: `core.jira_fetcher.JiraFetcher` (wraps it)
- Produces: MCP tools `jira_fetch_ticket`, `jira_fetch_linked_issues`, `jira_search` — consumed by Task 3's `mcp_client.py`

- [ ] **Step 1: Add `mcp` dependency to `pyproject.toml`**

Add `"mcp[server]>=1.0",` to the `dependencies` list in `pyproject.toml`:

```toml
dependencies = [
    # HTTP
    "httpx>=0.27",

    # MCP
    "mcp[server]>=1.0",

    # ... rest unchanged ...
]
```

Then install: `pip install -e ".[dev]"`

- [ ] **Step 2: Write the failing test**

Create `tests/unit/test_jira_mcp_server.py`:

```python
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
```

- [ ] **Step 3: Run test to verify it fails**

Run: `pytest tests/unit/test_jira_mcp_server.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'core.jira_mcp_server'`

- [ ] **Step 4: Write implementation**

Create `core/jira_mcp_server.py`:

```python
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
import sys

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
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/unit/test_jira_mcp_server.py -v`
Expected: All PASS

- [ ] **Step 6: Commit**

```bash
git add core/jira_mcp_server.py tests/unit/test_jira_mcp_server.py pyproject.toml
git commit -m "feat(mcp): add Jira MCP server wrapping jira_fetcher with 3 tools"
```

---

### Task 3: MCP Client with REST Fallback — `agents/agent1/mcp_client.py`

**Files:**
- Create: `agents/agent1/mcp_client.py`
- Test: `tests/unit/test_mcp_client.py`

**Interfaces:**
- Consumes: `core.jira_mcp_server` (via subprocess), `core.jira_fetcher.JiraFetcher` (fallback)
- Produces: `async fetch_ticket(ticket_url_or_id: str) -> dict`, `async fetch_linked_issues(ticket_url_or_id: str) -> list[dict]` — consumed by Task 5 (enhanced `run()`)

- [ ] **Step 1: Write the failing test**

Create `tests/unit/test_mcp_client.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/test_mcp_client.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Write implementation**

Create `agents/agent1/mcp_client.py`:

```python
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/unit/test_mcp_client.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
git add agents/agent1/mcp_client.py tests/unit/test_mcp_client.py
git commit -m "feat(agent1): add MCP client with REST fallback for Jira connectivity"
```

---

### Task 4: Requirement Extractor — `agents/agent1/requirement_extractor.py`

**Files:**
- Create: `agents/agent1/requirement_extractor.py`
- Test: `tests/unit/test_requirement_extractor.py`

**Interfaces:**
- Consumes: `core.contracts.Requirement`, `core.contracts.StructuredRequirements`, `core.contracts.AcceptanceCriterion`
- Produces: `extract(ticket_data: dict, linked_issues: list[dict]) -> StructuredRequirements` — consumed by Task 5 and Task 5's traceability builder

- [ ] **Step 1: Write the failing test**

Create `tests/unit/test_requirement_extractor.py`:

```python
"""
tests/unit/test_requirement_extractor.py
==========================================
Unit tests for agents/agent1/requirement_extractor.py
"""

from __future__ import annotations

import pytest

from agents.agent1.requirement_extractor import (
    extract,
    _extract_from_description,
    _extract_from_acs,
    _categorize_requirement,
)
from core.contracts import AcceptanceCriterion, Requirement, StructuredRequirements


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _ac(text: str, testable: bool = True) -> AcceptanceCriterion:
    return AcceptanceCriterion(text=text, is_testable=testable, ambiguity_score=0.0)


def _ticket(
    ticket_id: str = "PROJ-1",
    description: str = "",
    acs: list | None = None,
) -> dict:
    return {
        "ticket_id": ticket_id,
        "summary": "Test ticket",
        "description": description,
        "acceptance_criteria": acs or [],
        "linked_issues": [],
        "labels": [],
        "raw_fields": {},
    }


# ---------------------------------------------------------------------------
# _extract_from_description
# ---------------------------------------------------------------------------

class TestExtractFromDescription:
    def test_extracts_must_statements(self):
        desc = "The system must validate all inputs. It must return 400 for invalid data."
        reqs = _extract_from_description(desc, "PROJ-1")
        texts = [r.text for r in reqs]
        assert any("must validate" in t.lower() for t in texts)

    def test_extracts_shall_statements(self):
        desc = "The API shall authenticate all requests."
        reqs = _extract_from_description(desc, "PROJ-1")
        assert len(reqs) >= 1

    def test_extracts_given_when_then(self):
        desc = "Given a valid token when calling /api then 200 is returned."
        reqs = _extract_from_description(desc, "PROJ-1")
        assert len(reqs) >= 1

    def test_empty_description_returns_empty(self):
        reqs = _extract_from_description("", "PROJ-1")
        assert reqs == []

    def test_source_field_is_description(self):
        desc = "The system must log all errors."
        reqs = _extract_from_description(desc, "PROJ-1")
        assert all(r.source_field == "description" for r in reqs)

    def test_no_requirements_in_plain_text(self):
        desc = "This is a nice feature we are building."
        reqs = _extract_from_description(desc, "PROJ-1")
        assert reqs == []


# ---------------------------------------------------------------------------
# _extract_from_acs
# ---------------------------------------------------------------------------

class TestExtractFromAcs:
    def test_one_requirement_per_ac(self):
        acs = [_ac("Given X when Y then Z"), _ac("When error then 500")]
        reqs = _extract_from_acs(acs, "PROJ-1")
        assert len(reqs) == 2

    def test_source_field_is_acceptance_criteria(self):
        acs = [_ac("Given X when Y then Z")]
        reqs = _extract_from_acs(acs, "PROJ-1")
        assert reqs[0].source_field == "acceptance_criteria"

    def test_linked_acs_contains_ac_text(self):
        acs = [_ac("Given X when Y then Z")]
        reqs = _extract_from_acs(acs, "PROJ-1")
        assert reqs[0].linked_acs == ["Given X when Y then Z"]

    def test_empty_acs_returns_empty(self):
        assert _extract_from_acs([], "PROJ-1") == []


# ---------------------------------------------------------------------------
# _categorize_requirement
# ---------------------------------------------------------------------------

class TestCategorizeRequirement:
    def test_functional_default(self):
        assert _categorize_requirement("The user can submit a form") == "functional"

    def test_non_functional_performance(self):
        assert _categorize_requirement("Response time must be under 200ms") == "non_functional"

    def test_non_functional_security(self):
        assert _categorize_requirement("All requests must be authenticated") == "non_functional"

    def test_dependency(self):
        assert _categorize_requirement("Depends on the auth service being deployed") == "dependency"

    def test_constraint(self):
        assert _categorize_requirement("Must comply with PCI-DSS requirements") == "constraint"


# ---------------------------------------------------------------------------
# extract (integration)
# ---------------------------------------------------------------------------

class TestExtract:
    def test_combines_description_and_ac_requirements(self):
        ticket = _ticket(
            description="The system must validate inputs.",
            acs=[_ac("Given valid input when submitted then 200 returned")],
        )
        result = extract(ticket, [])
        assert isinstance(result, StructuredRequirements)
        assert result.total_requirements >= 2

    def test_sequential_ids(self):
        ticket = _ticket(
            description="The system must validate. The system must log.",
            acs=[_ac("Given X when Y then Z")],
        )
        result = extract(ticket, [])
        ids = [r.id for r in result.requirements]
        assert ids[0] == "REQ-001"
        assert ids[1] == "REQ-002"

    def test_epic_context_from_linked_issues(self):
        ticket = _ticket()
        linked = [
            {"ticket_id": "PROJ-EPIC-1", "summary": "Payment Epic", "relationship": "epic_child", "description": "All payment features"}
        ]
        result = extract(ticket, linked)
        assert result.epic_context == "Payment Epic: All payment features"

    def test_dependency_requirements_from_blockers(self):
        ticket = _ticket()
        linked = [
            {"ticket_id": "PROJ-2", "summary": "Auth service", "relationship": "blocked_by", "description": "Auth must be deployed first"}
        ]
        result = extract(ticket, linked)
        assert len(result.dependency_requirements) >= 1
        assert result.dependency_requirements[0].category == "dependency"

    def test_subtask_requirements_extracted(self):
        ticket = _ticket()
        linked = [
            {"ticket_id": "PROJ-3", "summary": "Validate email format", "relationship": "subtask_of", "description": "Email must match RFC 5322"}
        ]
        result = extract(ticket, linked)
        assert any(r.source_field == "linked:PROJ-3" for r in result.requirements)

    def test_empty_ticket_returns_zero_requirements(self):
        ticket = _ticket(description="", acs=[])
        result = extract(ticket, [])
        assert result.total_requirements == 0
        assert result.requirements == []

    def test_ticket_id_preserved(self):
        ticket = _ticket(ticket_id="RISK-99")
        result = extract(ticket, [])
        assert result.ticket_id == "RISK-99"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/test_requirement_extractor.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Write implementation**

Create `agents/agent1/requirement_extractor.py`:

```python
"""
agents/agent1/requirement_extractor.py
=========================================
Heuristic extraction of structured requirements from Jira ticket data.

No LLM calls — pure keyword/pattern matching for deterministic, fast results.
"""

from __future__ import annotations

import re

from core.contracts import AcceptanceCriterion, Requirement, StructuredRequirements


# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

_REQUIREMENT_PATTERNS = re.compile(
    r"(must|shall|given\b.*?\bwhen\b.*?\bthen|required to|needs to|has to)",
    re.IGNORECASE,
)

_NON_FUNCTIONAL_KEYWORDS = frozenset({
    "performance", "latency", "response time", "throughput", "scalab",
    "security", "authenticat", "authoriz", "encrypt", "ssl", "tls",
    "availability", "uptime", "sla", "disaster recovery",
    "monitoring", "logging", "observab",
})

_CONSTRAINT_KEYWORDS = frozenset({
    "comply", "compliance", "regulation", "regulatory", "pci", "gdpr",
    "sox", "hipaa", "audit", "policy", "standard",
})

_DEPENDENCY_KEYWORDS = frozenset({
    "depends on", "dependency", "blocked by", "requires deployment",
    "prerequisite", "upstream",
})


# ---------------------------------------------------------------------------
# Internal helpers (exposed for unit testing)
# ---------------------------------------------------------------------------

def _extract_from_description(description: str, ticket_id: str) -> list[Requirement]:
    """Extract requirement statements from free-text description."""
    if not description:
        return []

    # Split into sentences
    sentences = re.split(r"(?<=[.!?])\s+", description.strip())
    requirements: list[Requirement] = []

    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        if _REQUIREMENT_PATTERNS.search(sentence):
            requirements.append(Requirement(
                id="",  # assigned later
                text=sentence,
                source_field="description",
                source_ticket=ticket_id,
                category=_categorize_requirement(sentence),
                linked_acs=[],
            ))

    return requirements


def _extract_from_acs(
    acs: list[AcceptanceCriterion], ticket_id: str
) -> list[Requirement]:
    """One requirement per acceptance criterion."""
    requirements: list[Requirement] = []
    for ac in acs:
        if isinstance(ac, dict):
            ac = AcceptanceCriterion.model_validate(ac)
        requirements.append(Requirement(
            id="",  # assigned later
            text=ac.text,
            source_field="acceptance_criteria",
            source_ticket=ticket_id,
            category=_categorize_requirement(ac.text),
            linked_acs=[ac.text],
        ))
    return requirements


def _categorize_requirement(text: str) -> str:
    """Categorize a requirement based on keyword heuristics."""
    lower = text.lower()

    for kw in _DEPENDENCY_KEYWORDS:
        if kw in lower:
            return "dependency"

    for kw in _CONSTRAINT_KEYWORDS:
        if kw in lower:
            return "constraint"

    for kw in _NON_FUNCTIONAL_KEYWORDS:
        if kw in lower:
            return "non_functional"

    return "functional"


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def extract(ticket_data: dict, linked_issues: list[dict]) -> StructuredRequirements:
    """Extract structured requirements from a ticket and its linked issues.

    Args:
        ticket_data: dict from jira_fetcher.fetch() or mcp_client.fetch_ticket()
        linked_issues: list of dicts from mcp_client.fetch_linked_issues()

    Returns:
        StructuredRequirements with sequential IDs and categorized requirements
    """
    ticket_id = ticket_data.get("ticket_id", "")
    description = ticket_data.get("description", "")
    raw_acs = ticket_data.get("acceptance_criteria", [])

    # Parse ACs into typed models if needed
    acs: list[AcceptanceCriterion] = []
    for item in raw_acs:
        if isinstance(item, AcceptanceCriterion):
            acs.append(item)
        elif isinstance(item, dict):
            acs.append(AcceptanceCriterion.model_validate(item))

    # Extract from primary ticket
    all_reqs: list[Requirement] = []
    all_reqs.extend(_extract_from_description(description, ticket_id))
    all_reqs.extend(_extract_from_acs(acs, ticket_id))

    # Extract from linked issues
    epic_context: str | None = None
    dependency_reqs: list[Requirement] = []

    for linked in linked_issues:
        link_id = linked.get("ticket_id", "")
        relationship = linked.get("relationship", "related")
        summary = linked.get("summary", "")
        desc = linked.get("description", "")

        if relationship == "epic_child":
            epic_context = f"{summary}: {desc}" if desc else summary
            continue

        if relationship in ("blocks", "blocked_by"):
            dep_req = Requirement(
                id="",
                text=f"{summary}: {desc}" if desc else summary,
                source_field=f"linked:{link_id}",
                source_ticket=link_id,
                category="dependency",
                linked_acs=[],
            )
            dependency_reqs.append(dep_req)
            all_reqs.append(dep_req)
            continue

        # Subtasks and related — extract as regular requirements
        if desc and _REQUIREMENT_PATTERNS.search(desc):
            all_reqs.append(Requirement(
                id="",
                text=desc,
                source_field=f"linked:{link_id}",
                source_ticket=link_id,
                category=_categorize_requirement(desc),
                linked_acs=[],
            ))
        elif summary:
            all_reqs.append(Requirement(
                id="",
                text=summary,
                source_field=f"linked:{link_id}",
                source_ticket=link_id,
                category=_categorize_requirement(summary),
                linked_acs=[],
            ))

    # Assign sequential IDs
    for i, req in enumerate(all_reqs, start=1):
        req.id = f"REQ-{i:03d}"

    for i, dep in enumerate(dependency_reqs):
        # Find matching req in all_reqs to sync ID
        for req in all_reqs:
            if req.source_ticket == dep.source_ticket and req.text == dep.text:
                dep.id = req.id
                break

    return StructuredRequirements(
        ticket_id=ticket_id,
        requirements=all_reqs,
        epic_context=epic_context,
        dependency_requirements=dependency_reqs,
        total_requirements=len(all_reqs),
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/unit/test_requirement_extractor.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
git add agents/agent1/requirement_extractor.py tests/unit/test_requirement_extractor.py
git commit -m "feat(agent1): add heuristic requirement extractor from Jira tickets"
```

---

### Task 5: Traceability Matrix — `agents/agent1/traceability.py`

**Files:**
- Create: `agents/agent1/traceability.py`
- Test: `tests/unit/test_traceability.py`

**Interfaces:**
- Consumes: `core.contracts.Requirement`, `core.contracts.AcceptanceCriterion`, `core.contracts.TraceabilityEntry`, `core.contracts.CoverageSummary`, `core.contracts.TraceabilityMatrix`
- Produces: `build_matrix(requirements: list[Requirement], acs: list[AcceptanceCriterion], ticket_id: str) -> TraceabilityMatrix` — consumed by Task 6

- [ ] **Step 1: Write the failing test**

Create `tests/unit/test_traceability.py`:

```python
"""
tests/unit/test_traceability.py
==================================
Unit tests for agents/agent1/traceability.py
"""

from __future__ import annotations

import pytest

from agents.agent1.traceability import build_matrix, _jaccard_similarity, _tokenize
from core.contracts import (
    AcceptanceCriterion,
    Requirement,
    TraceabilityMatrix,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _req(id: str, text: str, source_field: str = "description") -> Requirement:
    return Requirement(
        id=id,
        text=text,
        source_field=source_field,
        source_ticket="PROJ-1",
        category="functional",
        linked_acs=[],
    )


def _ac(text: str, testable: bool = True) -> AcceptanceCriterion:
    return AcceptanceCriterion(text=text, is_testable=testable, ambiguity_score=0.0)


# ---------------------------------------------------------------------------
# _tokenize
# ---------------------------------------------------------------------------

class TestTokenize:
    def test_lowercases_and_splits(self):
        tokens = _tokenize("The System Must Validate")
        assert "system" in tokens
        assert "validate" in tokens

    def test_removes_stopwords(self):
        tokens = _tokenize("the a an is are was were")
        assert len(tokens) == 0

    def test_empty_string(self):
        assert _tokenize("") == set()


# ---------------------------------------------------------------------------
# _jaccard_similarity
# ---------------------------------------------------------------------------

class TestJaccardSimilarity:
    def test_identical_sets(self):
        assert _jaccard_similarity({"a", "b"}, {"a", "b"}) == pytest.approx(1.0)

    def test_disjoint_sets(self):
        assert _jaccard_similarity({"a"}, {"b"}) == pytest.approx(0.0)

    def test_partial_overlap(self):
        # {a, b} ∩ {b, c} = {b}, union = {a, b, c} → 1/3
        assert _jaccard_similarity({"a", "b"}, {"b", "c"}) == pytest.approx(1 / 3)

    def test_empty_sets(self):
        assert _jaccard_similarity(set(), set()) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# build_matrix
# ---------------------------------------------------------------------------

class TestBuildMatrix:
    def test_covered_requirement(self):
        reqs = [_req("REQ-001", "System must validate user input")]
        acs = [_ac("Given invalid user input when submitted then validation error returned")]
        matrix = build_matrix(reqs, acs, "PROJ-1")

        assert matrix.ticket_id == "PROJ-1"
        assert len(matrix.entries) == 1
        assert matrix.entries[0].coverage_status == "covered"
        assert matrix.entries[0].ac_text is not None

    def test_uncovered_requirement(self):
        reqs = [_req("REQ-001", "System must send email notifications")]
        acs = [_ac("Given valid payment when processed then receipt generated")]
        matrix = build_matrix(reqs, acs, "PROJ-1")

        assert matrix.entries[0].coverage_status == "uncovered"
        assert matrix.entries[0].ac_text is None

    def test_partial_coverage(self):
        reqs = [_req("REQ-001", "System must validate input data format")]
        acs = [_ac("Data format checked", testable=False)]
        matrix = build_matrix(reqs, acs, "PROJ-1")

        # Low similarity but some overlap → partial, or untestable AC → partial
        entry = matrix.entries[0]
        assert entry.coverage_status in ("partial", "uncovered")

    def test_coverage_summary_counts(self):
        reqs = [
            _req("REQ-001", "System must validate user input"),
            _req("REQ-002", "System must send email notifications"),
        ]
        acs = [_ac("Given invalid user input when submitted then validation error returned")]
        matrix = build_matrix(reqs, acs, "PROJ-1")

        summary = matrix.coverage_summary
        assert summary.total_requirements == 2
        assert summary.covered + summary.partial + summary.uncovered == 2

    def test_coverage_percent_calculated(self):
        reqs = [_req("REQ-001", "System must validate user input")]
        acs = [_ac("Given invalid user input when submitted then validation error returned")]
        matrix = build_matrix(reqs, acs, "PROJ-1")

        assert matrix.coverage_summary.coverage_percent == pytest.approx(100.0)

    def test_empty_requirements(self):
        matrix = build_matrix([], [_ac("Some AC")], "PROJ-1")
        assert matrix.entries == []
        assert matrix.coverage_summary.total_requirements == 0
        assert matrix.coverage_summary.coverage_percent == pytest.approx(0.0)

    def test_empty_acs(self):
        reqs = [_req("REQ-001", "System must do something")]
        matrix = build_matrix(reqs, [], "PROJ-1")
        assert matrix.entries[0].coverage_status == "uncovered"
        assert matrix.coverage_summary.uncovered == 1

    def test_source_fields_preserved(self):
        reqs = [_req("REQ-001", "Must validate", source_field="linked:PROJ-2")]
        matrix = build_matrix(reqs, [], "PROJ-1")
        assert matrix.entries[0].source_field == "linked:PROJ-2"

    def test_multiple_acs_best_match_chosen(self):
        reqs = [_req("REQ-001", "System must validate user input format")]
        acs = [
            _ac("Given valid payment when processed then receipt generated"),
            _ac("Given invalid user input format when submitted then validation error"),
        ]
        matrix = build_matrix(reqs, acs, "PROJ-1")
        assert "input" in matrix.entries[0].ac_text.lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/test_traceability.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Write implementation**

Create `agents/agent1/traceability.py`:

```python
"""
agents/agent1/traceability.py
================================
Builds a traceability matrix mapping requirements to acceptance criteria.

Uses Jaccard similarity on tokenized words — no LLM calls.
Thresholds: >= 0.3 = covered, 0.1–0.3 = partial, < 0.1 = uncovered.
"""

from __future__ import annotations

from core.contracts import (
    AcceptanceCriterion,
    CoverageSummary,
    Requirement,
    TraceabilityEntry,
    TraceabilityMatrix,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_COVERED_THRESHOLD = 0.3
_PARTIAL_THRESHOLD = 0.1

_STOPWORDS = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did", "will", "would", "could",
    "should", "may", "might", "shall", "can", "to", "of", "in", "for",
    "on", "with", "at", "by", "from", "as", "into", "through", "during",
    "before", "after", "above", "below", "between", "and", "but", "or",
    "not", "no", "nor", "so", "yet", "both", "either", "neither", "each",
    "every", "all", "any", "few", "more", "most", "other", "some", "such",
    "than", "too", "very", "just", "also", "it", "its", "this", "that",
    "these", "those", "i", "we", "you", "he", "she", "they", "me", "us",
    "him", "her", "them", "my", "our", "your", "his", "their",
})


# ---------------------------------------------------------------------------
# Helpers (exposed for testing)
# ---------------------------------------------------------------------------

def _tokenize(text: str) -> set[str]:
    """Lowercase, split on non-alpha, remove stopwords."""
    if not text:
        return set()
    words = set(w for w in text.lower().split() if w.isalpha())
    return words - _STOPWORDS


def _jaccard_similarity(set_a: set[str], set_b: set[str]) -> float:
    """Jaccard index: |A ∩ B| / |A ∪ B|."""
    if not set_a and not set_b:
        return 0.0
    intersection = set_a & set_b
    union = set_a | set_b
    return len(intersection) / len(union) if union else 0.0


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def build_matrix(
    requirements: list[Requirement],
    acs: list[AcceptanceCriterion],
    ticket_id: str,
) -> TraceabilityMatrix:
    """Build traceability matrix matching requirements to ACs.

    Args:
        requirements: extracted requirements from requirement_extractor
        acs: acceptance criteria from the ticket
        ticket_id: the primary ticket ID

    Returns:
        TraceabilityMatrix with coverage status for each requirement
    """
    if not requirements:
        return TraceabilityMatrix(
            ticket_id=ticket_id,
            entries=[],
            coverage_summary=CoverageSummary(
                total_requirements=0,
                covered=0,
                partial=0,
                uncovered=0,
                coverage_percent=0.0,
            ),
        )

    # Tokenize all ACs upfront
    ac_tokens = [(ac, _tokenize(ac.text)) for ac in acs]

    entries: list[TraceabilityEntry] = []
    covered = 0
    partial = 0
    uncovered = 0

    for req in requirements:
        req_tokens = _tokenize(req.text)

        best_score = 0.0
        best_ac: AcceptanceCriterion | None = None

        for ac, tokens in ac_tokens:
            score = _jaccard_similarity(req_tokens, tokens)
            if score > best_score:
                best_score = score
                best_ac = ac

        if best_score >= _COVERED_THRESHOLD and best_ac and best_ac.is_testable:
            status = "covered"
            covered += 1
        elif best_score >= _PARTIAL_THRESHOLD and best_ac:
            status = "partial"
            partial += 1
        else:
            status = "uncovered"
            uncovered += 1
            best_ac = None

        entries.append(TraceabilityEntry(
            requirement_id=req.id,
            source_ticket=req.source_ticket,
            source_field=req.source_field,
            source_text=req.text,
            ac_text=best_ac.text if best_ac else None,
            ac_testable=best_ac.is_testable if best_ac else False,
            coverage_status=status,
        ))

    total = len(requirements)
    coverage_pct = (covered / total * 100.0) if total > 0 else 0.0

    return TraceabilityMatrix(
        ticket_id=ticket_id,
        entries=entries,
        coverage_summary=CoverageSummary(
            total_requirements=total,
            covered=covered,
            partial=partial,
            uncovered=uncovered,
            coverage_percent=round(coverage_pct, 2),
        ),
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/unit/test_traceability.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
git add agents/agent1/traceability.py tests/unit/test_traceability.py
git commit -m "feat(agent1): add traceability matrix with Jaccard similarity matching"
```

---

### Task 6: Enhanced Agent 1 `run()` and `autoqa/run.py` Integration

**Files:**
- Modify: `agents/agent1/__init__.py` (new scoring formula, wire new components)
- Modify: `autoqa/run.py` (pass `ticket_url_or_id` string instead of `jira_raw` dict)
- Test: `tests/unit/test_agent1_enhanced.py`

**Interfaces:**
- Consumes: `agents.agent1.mcp_client.fetch_ticket()`, `agents.agent1.mcp_client.fetch_linked_issues()`, `agents.agent1.requirement_extractor.extract()`, `agents.agent1.traceability.build_matrix()`, all contract models from Task 1
- Produces: Enhanced `TicketQualityOutput` with `structured_requirements`, `traceability_matrix`, `linked_issue_context` fields populated

- [ ] **Step 1: Write the failing test**

Create `tests/unit/test_agent1_enhanced.py`:

```python
"""
tests/unit/test_agent1_enhanced.py
=====================================
Tests for enhanced Agent 1 — new run() signature and traceability scoring.
Does NOT modify test_agent1.py — the legacy run(jira_raw) tests stay as-is.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

import agents.agent1 as agent1
from core.contracts import AcceptanceCriterion, TicketQualityOutput


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _ac(text: str, testable: bool = True) -> AcceptanceCriterion:
    return AcceptanceCriterion(text=text, is_testable=testable, ambiguity_score=0.0)


def _mock_ticket(
    ticket_id: str = "PROJ-1",
    description: str = "The system must validate all user input. It must return 400 for invalid data.",
    acs: list | None = None,
    linked_issues: list[str] | None = None,
) -> dict:
    return {
        "ticket_id": ticket_id,
        "summary": "Test ticket",
        "description": description,
        "acceptance_criteria": acs or [
            _ac("Given invalid user input when submitted then validation error returned"),
        ],
        "linked_issues": linked_issues or ["PROJ-2"],
        "labels": ["backend"],
        "raw_fields": {
            "issuelinks": [
                {
                    "type": {"name": "Blocks", "outward": "blocks"},
                    "outwardIssue": {"key": "PROJ-2", "fields": {"summary": "Blocker"}},
                }
            ]
        },
    }


def _mock_linked() -> list[dict]:
    return [
        {
            "ticket_id": "PROJ-2",
            "summary": "Auth service dependency",
            "relationship": "blocks",
            "description": "Auth service must be deployed first",
        }
    ]


# ---------------------------------------------------------------------------
# Enhanced run() with ticket_url_or_id
# ---------------------------------------------------------------------------

class TestEnhancedRun:
    @pytest.mark.asyncio
    async def test_run_with_string_input(self):
        with patch("agents.agent1.mcp_client.fetch_ticket", AsyncMock(return_value=_mock_ticket())):
            with patch("agents.agent1.mcp_client.fetch_linked_issues", AsyncMock(return_value=_mock_linked())):
                result = await agent1.run("PROJ-1")

        assert isinstance(result, TicketQualityOutput)
        assert result.ticket_id == "PROJ-1"

    @pytest.mark.asyncio
    async def test_structured_requirements_populated(self):
        with patch("agents.agent1.mcp_client.fetch_ticket", AsyncMock(return_value=_mock_ticket())):
            with patch("agents.agent1.mcp_client.fetch_linked_issues", AsyncMock(return_value=_mock_linked())):
                result = await agent1.run("PROJ-1")

        assert result.structured_requirements is not None
        assert result.structured_requirements.total_requirements >= 1

    @pytest.mark.asyncio
    async def test_traceability_matrix_populated(self):
        with patch("agents.agent1.mcp_client.fetch_ticket", AsyncMock(return_value=_mock_ticket())):
            with patch("agents.agent1.mcp_client.fetch_linked_issues", AsyncMock(return_value=_mock_linked())):
                result = await agent1.run("PROJ-1")

        assert result.traceability_matrix is not None
        assert result.traceability_matrix.coverage_summary.total_requirements >= 1

    @pytest.mark.asyncio
    async def test_linked_issue_context_populated(self):
        with patch("agents.agent1.mcp_client.fetch_ticket", AsyncMock(return_value=_mock_ticket())):
            with patch("agents.agent1.mcp_client.fetch_linked_issues", AsyncMock(return_value=_mock_linked())):
                result = await agent1.run("PROJ-1")

        assert result.linked_issue_context is not None
        assert len(result.linked_issue_context) == 1
        assert result.linked_issue_context[0].ticket_id == "PROJ-2"

    @pytest.mark.asyncio
    async def test_traceability_score_in_composite(self):
        with patch("agents.agent1.mcp_client.fetch_ticket", AsyncMock(return_value=_mock_ticket())):
            with patch("agents.agent1.mcp_client.fetch_linked_issues", AsyncMock(return_value=_mock_linked())):
                result = await agent1.run("PROJ-1")

        assert 0.0 <= result.ticket_quality_score <= 100.0

    @pytest.mark.asyncio
    async def test_uncovered_requirements_added_to_gaps(self):
        ticket = _mock_ticket(
            description="The system must send email notifications.",
            acs=[_ac("Given valid payment when processed then receipt generated")],
        )
        with patch("agents.agent1.mcp_client.fetch_ticket", AsyncMock(return_value=ticket)):
            with patch("agents.agent1.mcp_client.fetch_linked_issues", AsyncMock(return_value=[])):
                result = await agent1.run("PROJ-1")

        uncovered_gaps = [g for g in result.gaps if "no matching AC" in g.lower() or "uncovered" in g.lower()]
        assert len(uncovered_gaps) >= 1


class TestEnhancedRunLegacyCompat:
    """Verify the legacy run(jira_raw: dict) path still works."""

    @pytest.mark.asyncio
    async def test_dict_input_still_works(self):
        raw = {
            "ticket_id": "PROJ-1",
            "summary": "Test",
            "description": "A short description",
            "acceptance_criteria": [],
            "linked_issues": [],
            "labels": [],
        }
        result = await agent1.run(raw)
        assert isinstance(result, TicketQualityOutput)
        assert result.ticket_id == "PROJ-1"
        # Legacy path: new fields should be None
        assert result.structured_requirements is None
        assert result.traceability_matrix is None
        assert result.linked_issue_context is None

    @pytest.mark.asyncio
    async def test_dict_input_uses_original_weights(self):
        raw = {
            "ticket_id": "PROJ-1",
            "summary": "Test",
            "description": " ".join(["word"] * 200),
            "acceptance_criteria": [_ac("Given X when Y then Z")],
            "linked_issues": ["PROJ-2", "PROJ-3"],
            "labels": [],
        }
        result = await agent1.run(raw)
        # With legacy weights: 100*0.40 + 100*0.25 + 60*0.20 + 100*0.15 = 92
        assert result.ticket_quality_score > 70.0


class TestCompositeScoreEnhanced:
    def test_new_weights_sum_to_one(self):
        from agents.agent1 import _composite_score_enhanced
        score = _composite_score_enhanced(100, 0, 100, 100, 100)
        assert score == pytest.approx(100.0)

    def test_new_formula_example(self):
        from agents.agent1 import _composite_score_enhanced
        # ac=80, ambiguity=30, linked=60, context=50, trace=75
        # 80*0.30 + 70*0.20 + 60*0.15 + 50*0.10 + 75*0.25
        # = 24 + 14 + 9 + 5 + 18.75 = 70.75
        score = _composite_score_enhanced(80, 30, 60, 50, 75)
        assert score == pytest.approx(70.75)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/test_agent1_enhanced.py -v`
Expected: FAIL — `run()` doesn't accept string input yet

- [ ] **Step 3: Update `agents/agent1/__init__.py`**

Replace the file content. Key changes:
- `run()` accepts either `str` (new path) or `dict` (legacy path)
- New path: calls `mcp_client`, `requirement_extractor`, `traceability`
- Legacy path: original logic with original weights (backward compatible)
- New `_composite_score_enhanced()` with 5 inputs

```python
"""
agents/agent1/__init__.py
=========================
Agent 1 — Jira Agent

INPUT:  ticket_url_or_id (str) for enhanced path, or raw dict for legacy path
OUTPUT: TicketQualityOutput (core/contracts.py)

Enhanced scoring formula:
  ticket_quality_score =
    (ac_completeness_score          * 0.30)
    + ((100 - ambiguity_score)      * 0.20)
    + (linked_coverage_score        * 0.15)
    + (context_sufficiency_score    * 0.10)
    + (traceability_coverage_score  * 0.25)

Legacy scoring formula (when run with dict input):
  ticket_quality_score =
    (ac_completeness_score   * 0.40)
    + ((100 - ambiguity_score) * 0.25)
    + (linked_coverage_score   * 0.20)
    + (context_sufficiency_score * 0.15)
"""

from __future__ import annotations

import re

from core.contracts import (
    AcceptanceCriterion,
    LinkedIssueContext,
    TicketQualityOutput,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_VAGUE_WORDS: frozenset[str] = frozenset(
    {"should", "maybe", "might", "appropriate", "reasonable"}
)
_VAGUE_PENALTY_PER_WORD: float = 15.0
_UNTESTABLE_AC_PENALTY: float = 15.0
_LINKED_FLOOR: float = 20.0
_LINKED_BOOST_PER_ISSUE: float = 20.0
_DESCRIPTION_MIN_WORDS: int = 50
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
        return (word_count / _DESCRIPTION_MIN_WORDS) * 40.0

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
    """Compute weighted composite ticket_quality_score (0–100). Legacy weights."""
    return (
        ac_completeness    * 0.40
        + (100.0 - ambiguity) * 0.25
        + linked_coverage  * 0.20
        + context_sufficiency * 0.15
    )


def _composite_score_enhanced(
    ac_completeness: float,
    ambiguity: float,
    linked_coverage: float,
    context_sufficiency: float,
    traceability_coverage: float,
) -> float:
    """Compute weighted composite ticket_quality_score (0–100). Enhanced weights."""
    return (
        ac_completeness       * 0.30
        + (100.0 - ambiguity) * 0.20
        + linked_coverage     * 0.15
        + context_sufficiency * 0.10
        + traceability_coverage * 0.25
    )


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def run(input_data: str | dict) -> TicketQualityOutput:
    """Score a Jira ticket for quality, extract requirements, and build traceability.

    Args:
        input_data: Either a ticket URL/ID string (enhanced path) or a raw dict
                    from jira_fetcher.fetch() (legacy path).

    Returns:
        TicketQualityOutput with scores, gaps, and (for enhanced path)
        structured_requirements, traceability_matrix, linked_issue_context.
    """
    if isinstance(input_data, str):
        return await _run_enhanced(input_data)
    return await _run_legacy(input_data)


async def _run_enhanced(ticket_url_or_id: str) -> TicketQualityOutput:
    """Enhanced path: MCP fetch → extract requirements → build traceability."""
    from agents.agent1 import mcp_client
    from agents.agent1.requirement_extractor import extract
    from agents.agent1.traceability import build_matrix

    # Step 1: Fetch ticket and linked issues
    jira_raw = await mcp_client.fetch_ticket(ticket_url_or_id)
    linked_issues = await mcp_client.fetch_linked_issues(ticket_url_or_id)

    ticket_id: str = jira_raw.get("ticket_id", "")
    if not ticket_id:
        raise ValueError("Fetched ticket is missing 'ticket_id'")

    summary: str = jira_raw.get("summary", "")
    description: str = jira_raw.get("description", "")
    raw_acs: list = jira_raw.get("acceptance_criteria", [])
    linked_ids: list[str] = jira_raw.get("linked_issues", [])
    labels: list[str] = jira_raw.get("labels", [])

    acs = _parse_ac_list(raw_acs)
    gaps: list[str] = []

    # Step 2: Score (existing logic)
    ac_completeness     = _score_ac_completeness(acs, gaps)
    ambiguity           = _score_ambiguity(acs)
    linked_coverage     = _score_linked_coverage(linked_ids, gaps)
    context_sufficiency = _score_context_sufficiency(description, gaps)

    if ambiguity > 0:
        vague_count = _count_vague_words([ac.text for ac in acs])
        gaps.append(
            f"Vague language detected ({vague_count} occurrence(s) of: "
            f"{', '.join(sorted(_VAGUE_WORDS))})"
        )

    # Step 3: Extract requirements
    structured_reqs = extract(jira_raw, linked_issues)

    # Step 4: Build traceability matrix
    trace_matrix = build_matrix(structured_reqs.requirements, acs, ticket_id)
    traceability_score = trace_matrix.coverage_summary.coverage_percent

    # Add uncovered requirements to gaps
    for entry in trace_matrix.entries:
        if entry.coverage_status == "uncovered":
            gaps.append(f"Requirement {entry.requirement_id} has no matching AC (uncovered)")

    # Step 5: Build linked issue context
    linked_context = [
        LinkedIssueContext(
            ticket_id=li["ticket_id"],
            summary=li.get("summary", ""),
            relationship=li.get("relationship", "related"),
            description=li.get("description", ""),
        )
        for li in linked_issues
    ]

    # Step 6: Enhanced composite score
    ticket_quality = _composite_score_enhanced(
        ac_completeness, ambiguity, linked_coverage,
        context_sufficiency, traceability_score,
    )

    return TicketQualityOutput(
        ticket_id=ticket_id,
        summary=summary,
        description=description,
        acceptance_criteria=acs,
        linked_issues=linked_ids,
        labels=labels,
        ac_completeness_score=round(ac_completeness, 2),
        ambiguity_score=round(ambiguity, 2),
        linked_coverage_score=round(linked_coverage, 2),
        context_sufficiency_score=round(context_sufficiency, 2),
        ticket_quality_score=round(ticket_quality, 2),
        gaps=gaps,
        structured_requirements=structured_reqs,
        traceability_matrix=trace_matrix,
        linked_issue_context=linked_context if linked_context else None,
    )


async def _run_legacy(jira_raw: dict) -> TicketQualityOutput:
    """Legacy path: same as original run() with original weights."""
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

    ac_completeness     = _score_ac_completeness(acs, gaps)
    ambiguity           = _score_ambiguity(acs)
    linked_coverage     = _score_linked_coverage(linked_issues, gaps)
    context_sufficiency = _score_context_sufficiency(description, gaps)

    if ambiguity > 0:
        vague_count = _count_vague_words([ac.text for ac in acs])
        gaps.append(
            f"Vague language detected ({vague_count} occurrence(s) of: "
            f"{', '.join(sorted(_VAGUE_WORDS))})"
        )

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
```

- [ ] **Step 4: Update `autoqa/run.py`**

Change the Agent 1 call from passing `jira_raw` dict to passing `jira_url` string:

Replace lines 68-82 in `autoqa/run.py`:

```python
    # ── Phase 1: Fetch ────────────────────────────────────────────────
    _log(verbose, "  Fetching Git PR...")
    git_fetcher  = GitFetcher(token=github_pat)
    git_raw = await git_fetcher.fetch(git_url)
    _log(verbose, f"  Git:  {git_raw.get('total_files_changed', 0)} files changed")

    # ── Phase 1: Agent 1 + Agent 2 (parallel) ────────────────────────
    _log(verbose, "  Running Agent 1 (Jira Agent) + Agent 2 (repo intelligence) in parallel...")
    ticket_quality, agent2_output = await asyncio.gather(
        agent1.run(jira_url),
        agent2.run(git_raw),
    )
    _log(verbose, f"  Ticket quality score: {ticket_quality.ticket_quality_score}")
    _log(verbose, f"  Agent 2 score:        {agent2_output.agent2_score}")
    _log(verbose, f"  Halting flags:        {agent2_output.halting_flags or 'none'}")
```

Also update the halt context block (around line 104) to use `ticket_quality.ticket_id` instead of `jira_raw.get("ticket_id")`:

```python
        halt_context = {
            "run_id":           run_id,
            "ticket_id":        ticket_quality.ticket_id,
            "pr_url":           git_url,
            "confidence_score": breakdown.composite_score,
            "gap_count":        0,
            "gaps":             [],
            "halting_flags":    [r.value for r in halt_report.halt_reasons],
        }
```

And the Phase 2 run_context block (around line 144):

```python
    run_context = {
        "run_id":           run_id,
        "ticket_id":        ticket_quality.ticket_id,
        "pr_url":           git_url,
        "confidence_score": breakdown.composite_score,
        "gap_count":        len(agent3_output.gaps),
        "gaps":             [g.model_dump() for g in agent3_output.gaps],
        "halting_flags":    [],
    }
```

Also remove the now-unused `JiraFetcher` import from `autoqa/run.py`:

```python
# Remove: from core.jira_fetcher import JiraFetcher
```

- [ ] **Step 5: Run all new tests**

Run: `pytest tests/unit/test_agent1_enhanced.py -v`
Expected: All PASS

- [ ] **Step 6: Run existing Agent 1 tests**

Run: `pytest tests/unit/test_agent1.py -v`
Expected: All 53 tests PASS (legacy dict path preserved)

- [ ] **Step 7: Run full test suite**

Run: `pytest tests/unit/ -v --tb=short`
Expected: 642 existing + new tests all PASS

- [ ] **Step 8: Commit**

```bash
git add agents/agent1/__init__.py autoqa/run.py tests/unit/test_agent1_enhanced.py
git commit -m "feat(agent1): enhance run() with MCP fetch, requirement extraction, and traceability scoring"
```

---

## Post-Implementation Verification

After all 6 tasks are complete:

- [ ] Run `pytest tests/unit/ -v` — all tests pass (642 original + new)
- [ ] Run `pytest tests/unit/test_agent1.py -v` — all 53 legacy tests pass unchanged
- [ ] Run `pytest tests/unit/test_contracts_jira_agent.py tests/unit/test_jira_mcp_server.py tests/unit/test_mcp_client.py tests/unit/test_requirement_extractor.py tests/unit/test_traceability.py tests/unit/test_agent1_enhanced.py -v` — all new tests pass
- [ ] Verify no imports of `JiraFetcher` remain in `autoqa/run.py`
- [ ] Verify `core/jira_fetcher.py` was NOT modified
