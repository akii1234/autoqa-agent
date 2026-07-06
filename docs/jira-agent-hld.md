# Jira Agent — High-Level Design (HLD)

**Version:** 1.0
**Date:** 2026-07-06
**Component:** Agent 1 — Jira Agent
**Project:** AutoQA Agent

---

## 1. Executive Summary

The Jira Agent is an enhanced component of the AutoQA pipeline that automates Jira story analysis, requirement extraction, quality scoring, and traceability validation. It connects to Jira via the Model Context Protocol (MCP) as primary transport, with REST API fallback, and produces structured, auditable outputs for downstream test generation.

**Key Capabilities:**
- Review Jira story structure and acceptance criteria with actionable quality scores
- Connect to Jira via MCP (primary) with REST API v3 fallback
- Extract and structure requirements from tickets and linked issues
- Validate outputs and establish full traceability from Jira fields to test cases

---

## 2. Business Context

### 2.1 Problem Statement

Manual review of Jira stories for testability is inconsistent, time-consuming, and lacks traceability. Teams often write tests without verifying whether every requirement has coverage, leading to compliance gaps.

### 2.2 Solution

The Jira Agent automates this process end-to-end:

```
Jira Ticket + Linked Issues
        |
        v
   Jira Agent (Agent 1)
   +---------------------------+
   | 1. Fetch via MCP/REST     |
   | 2. Extract requirements   |
   | 3. Score quality           |
   | 4. Build traceability      |
   +---------------------------+
        |
        v
  TicketQualityOutput
  (scores, requirements, traceability matrix)
        |
        v
  Downstream Pipeline
  (Agent 2-7: reconcile, generate tests, dispatch)
```

### 2.3 Key Stakeholders

| Role | Interaction |
|------|-------------|
| QA Engineers | Receive structured requirements and quality feedback |
| Developers | Get traceability matrix showing AC coverage gaps |
| Compliance/Audit | Full traceability chain: Jira field -> requirement -> AC -> test |
| Project Managers | Story quality scores before development begins |

---

## 3. Architecture Overview

### 3.1 Component Diagram

```
+------------------------------------------------------------------+
|                        AutoQA Pipeline                            |
|                                                                   |
|  +--------------------+     +----------------------------------+  |
|  |   MCP Server       |     |   Agent 1 — Jira Agent          |  |
|  |  (core/jira_mcp_   |     |                                  |  |
|  |   server.py)        |<--->|  mcp_client.py                  |  |
|  |                     |     |    |                              |  |
|  |  Tools:             |     |    v                              |  |
|  |  - fetch_ticket     |     |  requirement_extractor.py        |  |
|  |  - fetch_linked     |     |    |                              |  |
|  |  - search (JQL)     |     |    v                              |  |
|  +--------------------+     |  scoring logic (existing)         |  |
|           |                  |    |                              |  |
|           v                  |    v                              |  |
|  +--------------------+     |  traceability.py                  |  |
|  | core/jira_fetcher  |     |    |                              |  |
|  | (REST API v3)      |     |    v                              |  |
|  | (fallback)         |     |  TicketQualityOutput (enhanced)   |  |
|  +--------------------+     +----------------------------------+  |
|                                          |                        |
|                     +--------------------+----+                   |
|                     v                    v     v                   |
|              Agent 2-3            Confidence   Agent 4-7          |
|           (code analysis)          Gate     (test generation)     |
+------------------------------------------------------------------+
```

### 3.2 System Boundaries

| Boundary | Protocol | Auth |
|----------|----------|------|
| Jira Cloud/Server | REST API v3 over HTTPS | PAT (Bearer token) |
| MCP Transport | stdio (local subprocess) | None (local process) |
| Pipeline Internal | Pydantic models (in-memory) | N/A |

### 3.3 Data Flow Summary

```
1. Input:  Jira ticket URL or ID (e.g., "RISK-1234")
2. Fetch:  MCP server spawned as subprocess -> calls JiraFetcher internally
           Fallback: direct JiraFetcher REST calls
3. Enrich: Linked issues fetched (blockers, epics, subtasks) — depth 1
4. Extract: Requirements parsed from description, ACs, and linked issues
5. Score:  5-component quality score computed
6. Trace:  Traceability matrix built (requirement <-> AC mapping)
7. Output: Enhanced TicketQualityOutput with all data attached
```

---

## 4. Key Design Decisions

| # | Decision | Rationale |
|---|----------|-----------|
| 1 | MCP as primary transport | Future-proof, reusable by any MCP-compatible tool (Claude Code, IDE extensions) |
| 2 | REST API as fallback | Resilience — works even if MCP server isn't running |
| 3 | Heuristic extraction (no LLM) | Deterministic, fast, auditable — no variance between runs |
| 4 | Jaccard similarity for traceability | Simple, explainable, no external dependencies |
| 5 | Optional new fields on output | 100% backward compatible — all 642 existing tests pass |
| 6 | Depth-1 link traversal | Prevents explosive fan-out; covers direct dependencies |

---

## 5. Quality Scoring Formula

### 5.1 Enhanced Formula (5 components)

```
ticket_quality_score =
    ac_completeness_score        * 0.30
  + (100 - ambiguity_score)      * 0.20
  + linked_coverage_score        * 0.15
  + context_sufficiency_score    * 0.10
  + traceability_coverage_score  * 0.25    <-- NEW
```

### 5.2 Score Components

| Component | Range | What it Measures |
|-----------|-------|------------------|
| AC Completeness | 0-100 | Are ACs present and testable? |
| Ambiguity | 0-100 | Vague language ("should", "maybe") |
| Linked Coverage | 20-100 | Are dependencies/blockers referenced? |
| Context Sufficiency | 0-100 | Is the description detailed enough? |
| Traceability Coverage | 0-100 | **NEW:** Do requirements have matching ACs? |

---

## 6. Integration Points

| Integration | Direction | Protocol | Purpose |
|-------------|-----------|----------|---------|
| Jira Cloud/Server | Outbound | REST API v3 | Fetch ticket data |
| Confidence Gate | Downstream | Pydantic model | ticket_quality_score feeds composite gate |
| Agent 3 (Reconciler) | Downstream | Pydantic model | gaps list feeds reconciliation |
| Agent 4 (Test Gen) | Downstream | Pydantic model | ACs and requirements seed test cases |

---

## 7. Non-Functional Requirements

| Requirement | Target |
|-------------|--------|
| Latency | < 5s for single ticket fetch (MCP path) |
| Fallback time | 5s timeout before REST fallback |
| On-premise | 100% — zero data egress |
| Determinism | Same input always produces same output (no LLM in scoring) |
| Backward Compat | All existing tests pass without modification |

---

## 8. Constraints and Assumptions

- Jira instance is accessible via REST API v3
- PAT authentication is used (Bearer token)
- Linked issue traversal is depth-1 only
- The MCP server runs as a local subprocess (no network deployment)
- All data stays on-premise — no external LLM calls for scoring or extraction
