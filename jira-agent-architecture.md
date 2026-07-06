# Jira Agent — Architecture Document

**Version:** 1.0
**Date:** 2026-07-06
**Component:** Agent 1 — Jira Agent
**Project:** AutoQA Agent — Compliance-Aware E2E Test Generation Platform

---

## 1. Introduction

### 1.1 Purpose

This document describes the architecture of the Jira Agent, the first agent in the AutoQA pipeline. It serves as a reference for developers, architects, and stakeholders to understand how the agent connects to Jira, processes ticket data, and produces structured, traceable outputs.

### 1.2 Scope

The Jira Agent (Agent 1) handles everything between "Jira ticket URL" and "scored, structured quality output." It does not generate tests (Agent 4-6), analyze code (Agent 2), or dispatch results (Agent 7).

### 1.3 Context in the AutoQA Pipeline

```
                        +--------------------------------------------------+
                        |              AutoQA Pipeline                      |
                        |                                                   |
  Jira Ticket URL ----->| [Agent 1: Jira Agent] ------+                    |
                        |                              |                    |
                        |                              v                    |
  GitHub PR URL ------->| [Agent 2: Repo Intel] --> [Agent 3: Reconciler]  |
                        |                              |                    |
                        |                         [Confidence Gate]         |
                        |                              |                    |
                        |           Phase 2 (if passed)|                    |
                        |                              v                    |
                        |     [Agent 4] -> [Agent 5] -> [Agent 6] -> [7]   |
                        |                                                   |
                        +--------------------------------------------------+
                                                   |
                                                   v
                                     pytest files, PR comment,
                                     Jira subtasks, Traceability report
```

---

## 2. Architecture Principles

| Principle | Application |
|-----------|-------------|
| **On-Premise First** | Zero data egress. All processing local. No cloud LLM calls in scoring. |
| **Protocol Abstraction** | MCP wraps REST — callers are transport-agnostic |
| **Graceful Degradation** | MCP fails silently to REST. Linked issue failures don't block primary analysis. |
| **Contract-Driven** | All inter-agent communication via pydantic models in `core/contracts.py` |
| **Backward Compatibility** | New fields are optional. Existing code paths preserved. |
| **Determinism** | Heuristic scoring — same input always produces same output |
| **Traceability** | Every requirement traces to its source Jira field |

---

## 3. Component Architecture

### 3.1 Layered View

```
+=====================================================================+
|                          AGENT 1 — JIRA AGENT                        |
|                                                                      |
|  +------------------+    +------------------+    +-----------------+ |
|  |                  |    |                  |    |                 | |
|  |   CONNECTIVITY   |    |    EXTRACTION    |    |   VALIDATION    | |
|  |      LAYER       |    |      LAYER       |    |     LAYER       | |
|  |                  |    |                  |    |                 | |
|  | mcp_client.py    |    | requirement_     |    | traceability.py | |
|  |                  |--->| extractor.py     |--->|                 | |
|  | fetch_ticket()   |    |                  |    | build_matrix()  | |
|  | fetch_linked()   |    | extract()        |    |                 | |
|  |                  |    |                  |    | Jaccard sim.    | |
|  +--------+---------+    +------------------+    +-----------------+ |
|           |                                                          |
|           |              +------------------+                        |
|           |              |                  |                        |
|           |              |     SCORING      |                        |
|           +------------->|      LAYER       |<-----------------------+
|                          |                  |
|                          | 5-component      |
|                          | weighted score   |
|                          |                  |
|                          +--------+---------+
|                                   |
|                                   v
|                          TicketQualityOutput
+=====================================================================+
```

### 3.2 Connectivity Layer

The connectivity layer abstracts Jira access behind a simple async interface.

```
                     +-------------------+
                     |   mcp_client.py   |
                     |                   |
                     | fetch_ticket()    |
                     | fetch_linked()    |
                     +--------+----------+
                              |
                    +---------+---------+
                    |                   |
              (primary)           (fallback)
                    |                   |
           +--------+--------+  +------+--------+
           |  MCP Server     |  | JiraFetcher   |
           |  (subprocess)   |  | (direct REST) |
           |                 |  |               |
           | stdio transport |  | httpx calls   |
           +--------+--------+  +------+--------+
                    |                   |
                    +--------+----------+
                             |
                    +--------+--------+
                    |  Jira REST API  |
                    |  (v3, HTTPS)    |
                    +-----------------+
```

**Why MCP?**
- Reusable: any MCP client (Claude Code, IDE plugins, other agents) can use the same server
- Standardized: follows Model Context Protocol specification
- Extensible: new tools (comments, transitions, attachments) can be added without changing clients
- Local: stdio transport means no network overhead, no auth complexity

**Why REST Fallback?**
- Resilience: MCP server process might not be available
- Simplicity: existing `jira_fetcher.py` is proven and well-tested
- Zero-config: works out of the box with just env vars

### 3.3 Extraction Layer

Converts messy Jira content into typed, categorized requirements.

```
+----------------------------------+
|     Jira Ticket (raw dict)       |
|                                  |
|  summary: "Add payment flow"     |
|  description: "The system must   |
|    validate all inputs. Must     |
|    return 400 for invalid..."    |
|  ACs: [                         |
|    "Given valid card when...",   |
|    "When error then 500..."     |
|  ]                               |
|  linked_issues: ["PROJ-2"]       |
+----------------------------------+
                |
                v
+----------------------------------+
|    Requirement Extractor         |
|                                  |
|  1. Parse description sentences  |
|     (must/shall/given-when-then) |
|  2. One requirement per AC       |
|  3. Walk linked issues:          |
|     - Epic -> epic_context       |
|     - Blocker -> dependency req  |
|     - Subtask -> sub-requirement |
|  4. Assign IDs (REQ-001, ...)    |
|  5. Categorize by keywords       |
+----------------------------------+
                |
                v
+----------------------------------+
|    StructuredRequirements        |
|                                  |
|  ticket_id: "PROJ-1"            |
|  requirements: [                 |
|    REQ-001: "must validate..."   |
|             category: functional |
|             source: description  |
|    REQ-002: "Given valid card.." |
|             category: functional |
|             source: AC           |
|    REQ-003: "Auth must deploy.." |
|             category: dependency |
|             source: linked:PROJ-2|
|  ]                               |
|  epic_context: "Payment Epic"    |
|  total_requirements: 3           |
+----------------------------------+
```

### 3.4 Validation Layer — Traceability

Maps every requirement to its closest acceptance criterion.

```
Requirements            Jaccard Similarity          Acceptance Criteria
+-------------+                                     +------------------+
| REQ-001:    |         score = 0.45                | AC-1: "Given     |
| "must       |  =============================>    | valid card when  |
|  validate   |         COVERED                     | charged then     |
|  inputs"    |                                     | receipt returned"|
+-------------+                                     +------------------+

+-------------+                                     +------------------+
| REQ-002:    |         score = 0.08                | AC-2: "When      |
| "must send  |  - - - - - - - - - - - - - ->      | error then 500   |
|  email      |         UNCOVERED                   | returned"        |
|  notifs"    |         (no match)                  |                  |
+-------------+                                     +------------------+

+-------------+
| REQ-003:    |         score = 0.22
| "auth must  |  ==============================>    (partial match)
|  deploy     |         PARTIAL
|  first"     |
+-------------+

                    Coverage Summary
                    +------------------+
                    | Total: 3         |
                    | Covered: 1       |
                    | Partial: 1       |
                    | Uncovered: 1     |
                    | Coverage: 33.3%  |
                    +------------------+
```

### 3.5 Scoring Layer

Five weighted components produce the final quality score.

```
+-------------------+--------+------------------------------------------+
|    Component      | Weight |             Measures                     |
+-------------------+--------+------------------------------------------+
| AC Completeness   |  0.30  | Are ACs present? Are they testable?      |
| Clarity           |  0.20  | Inverse of vague word count              |
| Linked Coverage   |  0.15  | Are dependencies referenced?             |
| Context           |  0.10  | Description word count vs threshold      |
| Traceability      |  0.25  | % of requirements with matching ACs      |
+-------------------+--------+------------------------------------------+
                                        |
                                        v
                              ticket_quality_score: 0-100
                                        |
                                        v
                              Feeds into Confidence Gate
                              (threshold: 60)
```

---

## 4. Data Architecture

### 4.1 Input/Output Contract

```
INPUT:
  ticket_url_or_id: str     # "RISK-1234" or "https://org.atlassian.net/browse/RISK-1234"

OUTPUT:
  TicketQualityOutput:
    # Core fields (existing)
    ticket_id: str
    summary: str
    description: str
    acceptance_criteria: list[AcceptanceCriterion]
    linked_issues: list[str]
    labels: list[str]
    ac_completeness_score: float      # 0-100
    ambiguity_score: float            # 0-100
    linked_coverage_score: float      # 20-100
    context_sufficiency_score: float  # 0-100
    ticket_quality_score: float       # 0-100 (composite)
    gaps: list[str]                   # Human-readable gap descriptions

    # Enhanced fields (new)
    structured_requirements: StructuredRequirements | None
    traceability_matrix: TraceabilityMatrix | None
    linked_issue_context: list[LinkedIssueContext] | None
```

### 4.2 Traceability Chain

```
Jira Source Field          Requirement              Acceptance Criterion       Test Case
+-----------------+    +---------------+    +------------------------+    +-------------+
| description     | -> | REQ-001       | -> | "Given valid input..." | -> | test_valid  |
| (line: "must    | -> | source_field: | -> | is_testable: true      | -> | _input_     |
|  validate...")  |    | "description" |    | coverage: "covered"    |    | returns_200 |
+-----------------+    +---------------+    +------------------------+    +-------------+

+-----------------+    +---------------+    +------------------------+
| linked:PROJ-2   | -> | REQ-003       | -> | None                   |    NO TEST
| (blocker desc)  |    | category:     |    | coverage: "uncovered"  |    (gap flagged)
|                 |    | "dependency"  |    |                        |
+-----------------+    +---------------+    +------------------------+
```

---

## 5. Deployment Architecture

```
+----------------------------------------------------------+
|                   Developer Machine                       |
|                                                           |
|  +------------------+                                     |
|  |  autoqa CLI      |                                     |
|  |  (autoqa run)    |                                     |
|  +--------+---------+                                     |
|           |                                               |
|  +--------+---------+                                     |
|  |  autoqa/run.py   |                                     |
|  +--------+---------+                                     |
|           |                                               |
|  +--------+------------------------------------------+    |
|  |  Agent 1 Process                                  |    |
|  |                                                    |    |
|  |  +------------------+    +-----------------------+ |    |
|  |  | mcp_client.py    |--->| MCP Server            | |    |
|  |  |                  |    | (subprocess via stdio) | |    |
|  |  |                  |    |                        | |    |
|  |  |  5s timeout      |    | jira_mcp_server.py    | |    |
|  |  |  then fallback   |    +-----------+------------+ |    |
|  |  +--------+---------+               |              |    |
|  |           |                          |              |    |
|  |           v                          v              |    |
|  |  +--------+---------+    +-----------+------------+ |    |
|  |  | JiraFetcher      |    | JiraFetcher            | |    |
|  |  | (fallback path)  |    | (inside MCP server)    | |    |
|  |  +--------+---------+    +-----------+------------+ |    |
|  |           |                          |              |    |
|  +-----------|--------------------------|------------- +    |
|              |                          |                   |
|              +-----------+--------------+                   |
|                          |                                  |
+--------------------------|----------------------------------+
                           |
                           v (HTTPS, Bearer PAT)
                  +--------+--------+
                  |  Jira Cloud /   |
                  |  Jira Server    |
                  |  REST API v3    |
                  +-----------------+
```

**Key Points:**
- Everything runs on the developer's machine (on-premise)
- MCP server is a subprocess — no separate deployment needed
- Only outbound connection: HTTPS to Jira REST API
- Auth: PAT via `JIRA_PAT` environment variable

---

## 6. Security Considerations

| Concern | Mitigation |
|---------|------------|
| Token exposure | PAT read from env vars only, never logged or stored in code |
| Data egress | Zero — all processing local, no cloud LLM calls |
| MCP transport | stdio (local pipes) — no network exposure |
| Jira API access | Read-only (GET requests only for fetch and search) |
| Linked issue access | Respects Jira's permission model — 401/403 handled gracefully |

---

## 7. Extensibility

The architecture supports future enhancements without breaking existing contracts:

| Extension | How |
|-----------|-----|
| New MCP tools (comments, transitions) | Add tool to `jira_mcp_server.py`, no client changes |
| LLM-powered extraction | Replace `requirement_extractor.py` internals, same interface |
| Custom scoring weights | Config-driven weights (org_settings.yaml) |
| New requirement categories | Add keywords to categorization sets |
| Deeper link traversal | Change depth limit in `_fetch_linked_issues_handler` |
| Additional traceability targets | Extend `TraceabilityEntry` with test_case_id field |

---

## 8. Glossary

| Term | Definition |
|------|------------|
| **AC** | Acceptance Criterion — testable condition on a Jira ticket |
| **MCP** | Model Context Protocol — standard for tool-based AI integrations |
| **PAT** | Personal Access Token — Jira authentication method |
| **Jaccard Similarity** | Set overlap metric: |A intersect B| / |A union B| |
| **Traceability Matrix** | Mapping from requirements to their covering ACs |
| **Confidence Gate** | Pipeline checkpoint that halts if quality is too low |
| **TicketQualityOutput** | Pydantic model — Agent 1's output contract |
| **stdio** | Standard I/O — MCP transport using stdin/stdout pipes |
