# Jira Agent — Design Specification

**Date:** 2026-07-06
**Branch:** feature/branch-11
**Status:** Draft

---

## 1. Overview

Enhance Agent 1 from a Jira quality checker into a full Jira Agent that:

1. **Reviews Jira story structure and acceptance criteria** — richer quality scoring with actionable feedback
2. **Connects to Jira via MCP** — MCP server as primary connectivity, existing REST fetcher as fallback
3. **Extracts and structures requirements** — normalizes messy Jira content into typed requirement models
4. **Validates outputs and establishes traceability** — full chain from Jira source field to extracted requirement to acceptance criterion

## 2. Architecture

Two components:

### 2.1 MCP Server (`core/jira_mcp_server.py`)

Standalone MCP server that wraps `core/jira_fetcher.py` and exposes Jira as tools via the Model Context Protocol. Reusable by any MCP-compatible tool.

### 2.2 Enhanced Agent 1 (`agents/agent1/`)

Expanded from quality checker to full Jira Agent with new submodules:

```
core/
├── jira_fetcher.py          # Existing — untouched, becomes REST fallback
├── jira_mcp_server.py       # NEW — MCP server exposing Jira tools

agents/agent1/
├── __init__.py              # Enhanced run() — orchestrates everything
├── mcp_client.py            # NEW — MCP client, falls back to jira_fetcher
├── requirement_extractor.py # NEW — structures requirements from raw ticket
└── traceability.py          # NEW — builds AC <> source field traceability matrix
```

### 2.3 Data Flow

```
MCP Server (primary) ──> Agent 1 mcp_client ──> requirement_extractor
REST fallback ─────────┘                          |
                                            existing scoring logic
                                                   |
                                            traceability matrix
                                                   |
                                         TicketQualityOutput (enhanced)
```

## 3. MCP Server — `core/jira_mcp_server.py`

A standalone MCP server built with the `mcp` Python SDK (`mcp[server]`).

### 3.1 Tools Exposed

| Tool                     | Description                                              | Returns                              |
|--------------------------|----------------------------------------------------------|--------------------------------------|
| `jira_fetch_ticket`      | Fetch a single ticket by ID or URL                       | Structured ticket dict (same shape as `jira_fetcher.fetch()`) |
| `jira_fetch_linked_issues` | Fetch all linked issues for a ticket (epics, subtasks, blockers) | List of structured ticket dicts with relationship types |
| `jira_search`            | JQL search (e.g., find all stories in an epic)           | List of ticket summaries             |

### 3.2 Implementation Details

- Uses `jira_fetcher.py` internally for actual REST calls — the MCP server is a protocol wrapper, not a reimplementation
- Auth: reads `JIRA_BASE_URL` and `JIRA_PAT` from environment (same as today)
- Transport: stdio (standard for local MCP servers)
- New dependency: `mcp` package (added to `pyproject.toml`)

### 3.3 Linked Issue Traversal

- `jira_fetch_linked_issues` walks `issuelinks` (inward + outward), plus parent epic and subtasks
- Depth limit of 1 (direct links only — no recursive graph walking)
- Returns each linked ticket with its relationship type (`blocks`, `is blocked by`, `subtask of`, `epic child`, `related`)

## 4. MCP Client & Fallback — `agents/agent1/mcp_client.py`

The glue layer that tries MCP first, falls back to REST.

### 4.1 Interface

```python
async def fetch_ticket(ticket_url_or_id: str) -> dict:
    """Returns structured ticket dict — caller doesn't know which path was used."""

async def fetch_linked_issues(ticket_url_or_id: str) -> list[dict]:
    """Returns list of linked ticket dicts with relationship types."""
```

### 4.2 Fallback Logic

1. Try connecting to MCP server via stdio subprocess
2. If MCP server is available: call `jira_fetch_ticket` / `jira_fetch_linked_issues` tools
3. If MCP connection fails (server not running, timeout, error): fall back to `core.jira_fetcher.JiraFetcher.fetch()`
4. For linked issues on REST fallback: fetch each linked ID individually via `jira_fetcher.fetch()` (uses the `linked_issues` list from the primary ticket)

### 4.3 Key Decisions

- MCP client spawns the server as a subprocess (`core/jira_mcp_server.py`) — no external process management needed
- Connection timeout: 5 seconds before falling back
- Fallback is silent — logged but no error raised to caller
- Returns the same dict shape regardless of path, so Agent 1's scoring logic doesn't change

## 5. Requirement Extractor — `agents/agent1/requirement_extractor.py`

Transforms raw Jira ticket data + linked issue context into structured requirements.

### 5.1 Models

```python
class Requirement(BaseModel):
    id: str                     # e.g. "REQ-001"
    text: str                   # normalized requirement statement
    source_field: str           # which Jira field it came from (description, AC, comment, linked issue)
    source_ticket: str          # ticket ID it originated from
    category: str               # "functional" | "non_functional" | "constraint" | "dependency"
    linked_acs: list[str]       # AC texts this requirement maps to

class StructuredRequirements(BaseModel):
    ticket_id: str
    requirements: list[Requirement]
    epic_context: str | None         # summary from parent epic, if linked
    dependency_requirements: list[Requirement]  # requirements inferred from linked blockers
    total_requirements: int
```

### 5.2 Extraction Logic

1. Parse primary ticket description: extract requirement statements (sentences with action verbs, "must", "shall", Given/When/Then)
2. Parse each AC: one requirement per AC
3. Parse linked issues by relationship type:
   - **Epic parent**: extract epic-level context (summary + description)
   - **Blockers / blocked-by**: extract as dependency requirements
   - **Subtasks**: extract as sub-requirements
4. Assign sequential IDs (`REQ-001`, `REQ-002`, ...)
5. Categorize each requirement based on keyword heuristics (performance/security keywords = `non_functional`, dependency references = `dependency`, etc.)

### 5.3 Constraints

- No LLM calls — pure heuristic extraction (keeps it deterministic and fast)
- No deduplication across tickets — keeps full provenance for traceability

## 6. Traceability Matrix — `agents/agent1/traceability.py`

Builds a full chain: Jira source field to extracted requirement to acceptance criterion.

### 6.1 Models

```python
class TraceabilityEntry(BaseModel):
    requirement_id: str          # "REQ-001"
    source_ticket: str           # "PROJ-1234"
    source_field: str            # "description" | "acceptance_criteria" | "linked:PROJ-1235"
    source_text: str             # original text from Jira
    ac_text: str | None          # matched AC, if any
    ac_testable: bool            # from AcceptanceCriterion.is_testable
    coverage_status: str         # "covered" | "partial" | "uncovered"

class CoverageSummary(BaseModel):
    total_requirements: int
    covered: int                 # requirement has a testable AC
    partial: int                 # requirement has AC but it's not testable
    uncovered: int               # requirement has no matching AC
    coverage_percent: float      # covered / total * 100

class TraceabilityMatrix(BaseModel):
    ticket_id: str
    entries: list[TraceabilityEntry]
    coverage_summary: CoverageSummary
```

### 6.2 Matching Logic

- Each `Requirement` from the extractor is matched against `AcceptanceCriterion` list using keyword overlap scoring (Jaccard similarity on tokenized words)
- Match threshold: >= 0.3 similarity = `covered`, 0.1–0.3 = `partial`, below 0.1 = `uncovered`
- No LLM calls — deterministic keyword matching
- Uncovered requirements feed into the existing `gaps` list in `TicketQualityOutput`

## 7. Enhanced Contract & Scoring

### 7.1 New Fields on `TicketQualityOutput`

All new fields are optional with `None` default — existing tests pass unchanged, downstream agents continue working.

```python
class LinkedIssueContext(BaseModel):
    ticket_id: str
    summary: str
    relationship: str    # "blocks" | "blocked_by" | "subtask_of" | "epic_child" | "related"
    description: str

class TicketQualityOutput(BaseModel):
    # ... all existing fields preserved ...

    # NEW
    structured_requirements: StructuredRequirements | None = None
    traceability_matrix: TraceabilityMatrix | None = None
    linked_issue_context: list[LinkedIssueContext] | None = None
```

### 7.2 Updated Scoring Formula

```
ticket_quality_score =
    ac_completeness_score        * 0.30   (was 0.40)
  + (100 - ambiguity_score)      * 0.20   (was 0.25)
  + linked_coverage_score        * 0.15   (was 0.20)
  + context_sufficiency_score    * 0.10   (was 0.15)
  + traceability_coverage_score  * 0.25   (NEW — from coverage_percent)
```

### 7.3 Enhanced `run()` Flow

```
1. mcp_client.fetch_ticket()          # MCP primary, REST fallback
2. mcp_client.fetch_linked_issues()   # MCP primary, REST fallback
3. requirement_extractor.extract()    # structure requirements
4. existing scoring logic             # preserved, weights adjusted
5. traceability.build_matrix()        # map requirements <> ACs
6. traceability coverage -> new score # feeds into composite
7. return enhanced TicketQualityOutput
```

## 8. Build Order

| Step | File | Description |
|------|------|-------------|
| 1 | `core/jira_mcp_server.py` | MCP server wrapping jira_fetcher |
| 2 | `agents/agent1/mcp_client.py` | MCP client with REST fallback |
| 3 | `agents/agent1/requirement_extractor.py` | Requirement extraction logic |
| 4 | `agents/agent1/traceability.py` | Traceability matrix builder |
| 5 | `core/contracts.py` | Add new models (Requirement, TraceabilityMatrix, LinkedIssueContext, etc.) |
| 6 | `agents/agent1/__init__.py` | Enhance run() to wire new components |
| 7 | `pyproject.toml` | Add `mcp` dependency |
| 8 | Tests | New test files for each new module |

## 9. Dependencies

- **New:** `mcp` package (`mcp[server]`) — MCP protocol SDK
- **Existing:** `httpx`, `pydantic` — no changes

## 10. `autoqa/run.py` Integration Change

Currently `run.py` calls `jira_fetcher.fetch()` then passes the dict to `agent1.run(jira_raw)`. With the enhancement, Agent 1 owns its own connectivity:

- `run.py` passes `ticket_url_or_id` (string) instead of `jira_raw` (dict) to `agent1.run()`
- Agent 1's `run()` signature changes: `run(ticket_url_or_id: str) -> TicketQualityOutput`
- `run.py` no longer imports or calls `JiraFetcher` directly for Agent 1 (Agent 1 handles it internally via `mcp_client`)
- `run.py` still needs `jira_raw` for its own `run_id`/metadata — Agent 1 returns everything needed in the enhanced `TicketQualityOutput`

## 11. What Does NOT Change

- `core/jira_fetcher.py` — untouched, used as REST fallback and by MCP server internally
- `agents/agent2/` through `agents/agent7/` — no changes
- `core/confidence_gate.py` — reads `ticket_quality_score` which is still present
- All 642 existing tests — new fields are optional, no breaking changes
