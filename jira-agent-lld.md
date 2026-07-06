# Jira Agent — Low-Level Design (LLD)

**Version:** 1.0
**Date:** 2026-07-06
**Component:** Agent 1 — Jira Agent
**Project:** AutoQA Agent

---

## 1. Module Inventory

```
core/
  jira_fetcher.py            # Existing — REST API v3 connector (UNCHANGED)
  jira_mcp_server.py         # NEW — MCP server wrapping jira_fetcher

agents/agent1/
  __init__.py                # MODIFIED — Enhanced run() with dual input support
  mcp_client.py              # NEW — MCP-first client with REST fallback
  requirement_extractor.py   # NEW — Heuristic requirement extraction
  traceability.py            # NEW — Jaccard-based traceability matrix

core/contracts.py            # MODIFIED — 6 new models + 3 optional fields
```

---

## 2. Data Models (core/contracts.py)

### 2.1 New Models

```python
class Requirement(BaseModel):
    id: str                     # "REQ-001", "REQ-002", ...
    text: str                   # Normalized requirement statement
    source_field: str           # "description" | "acceptance_criteria" | "linked:{ticket_id}"
    source_ticket: str          # Jira ticket ID it came from
    category: str               # "functional" | "non_functional" | "constraint" | "dependency"
    linked_acs: list[str]       # AC texts this requirement maps to

class StructuredRequirements(BaseModel):
    ticket_id: str
    requirements: list[Requirement]
    epic_context: str | None           # Summary from parent epic
    dependency_requirements: list[Requirement]
    total_requirements: int

class LinkedIssueContext(BaseModel):
    ticket_id: str
    summary: str
    relationship: str           # "blocks" | "blocked_by" | "subtask_of" | "epic_child" | "related"
    description: str

class TraceabilityEntry(BaseModel):
    requirement_id: str         # "REQ-001"
    source_ticket: str
    source_field: str
    source_text: str            # Original text from Jira
    ac_text: str | None         # Best-matching AC, if any
    ac_testable: bool
    coverage_status: str        # "covered" | "partial" | "uncovered"

class CoverageSummary(BaseModel):
    total_requirements: int
    covered: int
    partial: int
    uncovered: int
    coverage_percent: float     # (covered / total) * 100

class TraceabilityMatrix(BaseModel):
    ticket_id: str
    entries: list[TraceabilityEntry]
    coverage_summary: CoverageSummary
```

### 2.2 Enhanced TicketQualityOutput

Three new optional fields appended (defaults to `None`):

```python
class TicketQualityOutput(BaseModel):
    # --- Existing fields (unchanged) ---
    ticket_id: str
    summary: str
    description: str
    acceptance_criteria: list[AcceptanceCriterion]
    linked_issues: list[str]
    labels: list[str]
    ac_completeness_score: float
    ambiguity_score: float
    linked_coverage_score: float
    context_sufficiency_score: float
    ticket_quality_score: float
    gaps: list[str]

    # --- NEW fields (optional for backward compat) ---
    structured_requirements: StructuredRequirements | None = None
    traceability_matrix: TraceabilityMatrix | None = None
    linked_issue_context: list[LinkedIssueContext] | None = None
```

---

## 3. Module Details

### 3.1 MCP Server — `core/jira_mcp_server.py`

**Purpose:** Exposes Jira as MCP tools via stdio transport. Protocol wrapper only — all REST logic lives in `jira_fetcher.py`.

**Class/Function Structure:**

```
_fetcher: JiraFetcher | None              # Module-level singleton
_get_fetcher() -> JiraFetcher             # Lazy-init singleton

_fetch_ticket_handler(ticket_url_or_id: str) -> dict
_fetch_linked_issues_handler(ticket_url_or_id: str) -> list[dict]
_search_handler(jql: str) -> list[dict]
_normalize_relationship(raw: str) -> str

create_server() -> Server                 # MCP Server factory
_main() -> None                           # stdio entrypoint
```

**MCP Tools:**

| Tool Name | Input Schema | Output |
|-----------|-------------|--------|
| `jira_fetch_ticket` | `{ticket_url_or_id: str}` | JSON-serialized ticket dict |
| `jira_fetch_linked_issues` | `{ticket_url_or_id: str}` | JSON-serialized list of linked dicts |
| `jira_search` | `{jql: str}` | JSON-serialized list of `{ticket_id, summary}` |

**Linked Issue Traversal Algorithm:**

```
1. Fetch primary ticket
2. Walk raw_fields.issuelinks:
   a. For each outwardIssue: fetch, classify relationship
   b. For each inwardIssue: fetch, classify relationship
3. Check raw_fields.parent:
   a. If exists: fetch epic, mark as "epic_child"
4. Return list of {ticket_id, summary, relationship, description}
   - Failed fetches are logged and skipped (not fatal)
```

**Relationship Normalization:**

| Jira Link Type | Normalized Value |
|----------------|------------------|
| "blocks" | `blocks` |
| "is blocked by" | `blocked_by` |
| "sub-task of" | `subtask_of` |
| "epic" (any) | `epic_child` |
| anything else | `related` |

---

### 3.2 MCP Client — `agents/agent1/mcp_client.py`

**Purpose:** Transparent Jira connectivity — caller doesn't know if MCP or REST was used.

**Public Interface:**

```python
async def fetch_ticket(ticket_url_or_id: str) -> dict
async def fetch_linked_issues(ticket_url_or_id: str) -> list[dict]
```

**Fallback Flow:**

```
fetch_ticket("PROJ-1234")
  |
  +---> _fetch_via_mcp("jira_fetch_ticket", {...})
  |       |
  |       +---> spawn subprocess: python core/jira_mcp_server.py
  |       +---> ClientSession.initialize() [5s timeout]
  |       +---> session.call_tool("jira_fetch_ticket", args)
  |       +---> parse JSON response -> return dict
  |       |
  |       X--- Exception (timeout, connection, parse error)
  |
  +---> _fetch_via_rest("PROJ-1234")
          |
          +---> JiraFetcher().fetch("PROJ-1234") -> dict
```

**Key Constants:**

```python
_MCP_SERVER_PATH = "<project_root>/core/jira_mcp_server.py"
_MCP_TIMEOUT = 5.0  # seconds
```

---

### 3.3 Requirement Extractor — `agents/agent1/requirement_extractor.py`

**Purpose:** Heuristic (no LLM) extraction of structured requirements.

**Public Interface:**

```python
def extract(ticket_data: dict, linked_issues: list[dict]) -> StructuredRequirements
```

**Internal Functions:**

```python
_extract_from_description(description: str, ticket_id: str) -> list[Requirement]
_extract_from_acs(acs: list[AcceptanceCriterion], ticket_id: str) -> list[Requirement]
_categorize_requirement(text: str) -> str
```

**Extraction Algorithm:**

```
Input: ticket_data dict + linked_issues list

Step 1: Extract from description
  - Split into sentences (on ". ", "! ", "? ")
  - Match against REQUIREMENT_PATTERNS regex:
    "must|shall|given.*when.*then|required to|needs to|has to"
  - Each match -> Requirement(source_field="description")

Step 2: Extract from ACs
  - One Requirement per AcceptanceCriterion
  - source_field = "acceptance_criteria"
  - linked_acs = [ac.text]

Step 3: Extract from linked issues
  - epic_child -> set epic_context (summary + description)
  - blocks/blocked_by -> Requirement(category="dependency")
  - subtask_of/related -> if description matches REQUIREMENT_PATTERNS,
    add as Requirement(source_field="linked:{ticket_id}")

Step 4: Assign sequential IDs
  - "REQ-001", "REQ-002", ... across all requirements

Step 5: Categorize each requirement
  - Check keyword sets in order: dependency -> constraint -> non_functional -> functional
```

**Categorization Keywords:**

| Category | Keywords |
|----------|----------|
| `dependency` | "depends on", "blocked by", "prerequisite", "upstream" |
| `constraint` | "comply", "regulation", "pci", "gdpr", "audit", "policy" |
| `non_functional` | "performance", "latency", "security", "authenticat", "availability", "monitoring" |
| `functional` | Default (no keyword match) |

---

### 3.4 Traceability Matrix — `agents/agent1/traceability.py`

**Purpose:** Map every extracted requirement to its best-matching AC.

**Public Interface:**

```python
def build_matrix(
    requirements: list[Requirement],
    acs: list[AcceptanceCriterion],
    ticket_id: str,
) -> TraceabilityMatrix
```

**Internal Functions:**

```python
_tokenize(text: str) -> set[str]          # Lowercase, split, remove stopwords
_jaccard_similarity(set_a, set_b) -> float # |A intersect B| / |A union B|
```

**Matching Algorithm:**

```
For each requirement:
  1. Tokenize requirement text (lowercase, remove stopwords)
  2. For each AC:
     a. Tokenize AC text
     b. Compute Jaccard similarity
     c. Track best score and best AC
  3. Classify:
     - score >= 0.3 AND ac.is_testable  -> "covered"
     - score >= 0.1                     -> "partial"
     - score < 0.1 OR no ACs           -> "uncovered"
  4. Create TraceabilityEntry with best match (or None if uncovered)

Compute CoverageSummary:
  - coverage_percent = (covered / total) * 100
```

**Thresholds:**

| Threshold | Value | Meaning |
|-----------|-------|---------|
| COVERED | >= 0.3 | Strong keyword overlap + testable AC |
| PARTIAL | >= 0.1 | Some overlap or untestable AC |
| UNCOVERED | < 0.1 | No meaningful match |

**Stopword List:** 80+ English stopwords (the, a, an, is, are, was, were, be, have, do, will, would, could, should, may, might, etc.)

---

### 3.5 Enhanced Agent 1 — `agents/agent1/__init__.py`

**Purpose:** Orchestrator — wires MCP client, requirement extractor, traceability, and scoring.

**Public Interface:**

```python
async def run(input_data: str | dict) -> TicketQualityOutput
```

**Dual-Path Dispatch:**

```python
if isinstance(input_data, str):
    return await _run_enhanced(input_data)    # New path
return await _run_legacy(input_data)          # Backward-compatible path
```

**Enhanced Path (`_run_enhanced`):**

```
Step 1: mcp_client.fetch_ticket(ticket_url_or_id)
Step 2: mcp_client.fetch_linked_issues(ticket_url_or_id)
Step 3: Score (existing logic — 4 components)
Step 4: requirement_extractor.extract(ticket_data, linked_issues)
Step 5: traceability.build_matrix(requirements, acs, ticket_id)
Step 6: Append uncovered requirements to gaps list
Step 7: Build LinkedIssueContext list
Step 8: _composite_score_enhanced(5 components)
Step 9: Return TicketQualityOutput with all new fields populated
```

**Legacy Path (`_run_legacy`):**

```
Identical to original run() — 4-component scoring, no new fields populated.
All existing tests continue to pass through this path.
```

**Scoring Functions:**

```python
# Legacy (4 components) — weights sum to 1.0
_composite_score(ac, ambiguity, linked, context) -> float
  # 0.40 + 0.25 + 0.20 + 0.15

# Enhanced (5 components) — weights sum to 1.0
_composite_score_enhanced(ac, ambiguity, linked, context, traceability) -> float
  # 0.30 + 0.20 + 0.15 + 0.10 + 0.25
```

---

## 4. Sequence Diagram — Enhanced Path

```
User/CLI         run.py           Agent 1          mcp_client        MCP Server       JiraFetcher
   |                |                |                  |                 |                |
   |-- run(url) --->|                |                  |                 |                |
   |                |-- run(url) --->|                  |                 |                |
   |                |                |-- fetch_ticket ->|                 |                |
   |                |                |                  |-- spawn ------->|                |
   |                |                |                  |-- call_tool --->|                |
   |                |                |                  |                 |-- fetch() ---->|
   |                |                |                  |                 |<-- dict -------|
   |                |                |                  |<-- JSON --------|                |
   |                |                |<-- dict ---------|                 |                |
   |                |                |                  |                 |                |
   |                |                |-- fetch_linked ->|                 |                |
   |                |                |                  |-- call_tool --->|                |
   |                |                |                  |                 |-- fetch(each)->|
   |                |                |                  |<-- JSON --------|                |
   |                |                |<-- list[dict] ---|                 |                |
   |                |                |                  |                 |                |
   |                |                |-- extract() ---->|                 |                |
   |                |                |  (requirement_extractor)           |                |
   |                |                |<-- StructuredRequirements          |                |
   |                |                |                  |                 |                |
   |                |                |-- build_matrix() |                 |                |
   |                |                |  (traceability)  |                 |                |
   |                |                |<-- TraceabilityMatrix              |                |
   |                |                |                  |                 |                |
   |                |                |-- score -------->|                 |                |
   |                |<-- TQO --------|                  |                 |                |
   |<-- result -----|                |                  |                 |                |
```

---

## 5. Error Handling Matrix

| Scenario | Handling | Impact |
|----------|----------|--------|
| MCP server fails to start | Silent fallback to REST | None — user unaware |
| MCP timeout (>5s) | Fallback to REST | Slight delay |
| REST API 401 | JiraFetchError raised | Pipeline halts |
| REST API 404 | JiraFetchError raised | Pipeline halts |
| Linked issue fetch fails | Skipped with warning log | Partial linked context |
| Both MCP + REST fail (linked) | Returns empty list | No linked context |
| Empty description | 0 requirements extracted | Low quality score |
| No ACs found | Gap added, score penalized | Actionable feedback |
| No requirements extracted | Empty traceability matrix | coverage_percent = 0 |

---

## 6. Test Coverage

| Module | Test File | Test Count |
|--------|-----------|------------|
| contracts (new models) | test_contracts_jira_agent.py | 12 |
| MCP server | test_jira_mcp_server.py | 10 |
| MCP client | test_mcp_client.py | 6 |
| Requirement extractor | test_requirement_extractor.py | ~15 |
| Traceability | test_traceability.py | ~10 |
| Enhanced Agent 1 | test_agent1_enhanced.py | ~10 |
| Legacy Agent 1 | test_agent1.py (existing) | 53 |

All tests mock HTTP calls — no external services required.
