# AutoQA Agent — Claude Code Session Guide

---

## Memory — carry forward, never contradict

- All agents communicate via pydantic models from `core/contracts.py` — never raw dicts
- All skill files loaded via `core/skill_registry.get_registry()` — never direct YAML reads
- All LLM calls via `core/llm_provider.get_provider()` — never call Ollama/Claude/OpenAI directly
- Agent 5 is being redesigned: RAG pipeline replaces YAML rule matching (in progress)
- Vector store for RAG: user-configurable (Chroma default, pgvector/FAISS optional)
- Document providers for RAG: pluggable (PDF, Confluence, URL, Text)
- Report name: Traceability report — never "SOX report" anywhere in code, UI, or docs
- ABCD Bank Risk Technology is a fictional reference — never use real org names
- Baseline: 642 tests passing, 0 failures (2 pre-existing failures fixed in Phase 9)
- Phase 1 pipeline: fully complete and integration-tested
- Phase 2 pipeline: fully complete (Agents 4–7 wired in autoqa/run.py)
- Agent 5 current state: YAML rule matcher (functional but scheduled for RAG redesign)
- confidence_gate threshold: 60 (configurable via org_settings.yaml)
- cc_priority threshold: 10 (cyclomatic complexity flag)
- cvss_critical threshold: 9.0 (CVE severity that halts the run)

---

## What this repo is

AutoQA Agent — compliance-aware, AI-powered E2E test generation platform.
Input: Jira ticket URL + GitHub PR URL.
Output: pytest files, GitHub PR comment, Jira subtasks, Traceability report.
Constraint: 100% on-premise. Zero data egress. Ollama default LLM.
Open source. MIT licence. ABCD Bank is the fictional reference implementation.

---

## Current build status

Phase 0  DONE  contracts.py, jira_fetcher.py, git_fetcher.py, confidence_gate.py
Phase 1  DONE  ss1_dependency.py                    54 tests
Phase 2  DONE  ss2_vulnerability.py + ss3_quality.py
Agent 1  DONE  Jira quality checker                 53 tests
Phase 3  DONE  ss4_signal.py + agent2/__init__.py   27 tests
Phase 5  DONE  agent3 + phase1 integration          52 tests
Phase 6  DONE  llm_provider + agent4 + agent5       69 tests
Phase 7  DONE  agent6 + agent7 + run.py wired       67 tests
Phase 8  DONE  skill_registry + skill_monitor       49 tests
Phase 9  DONE  setup wizard + feedback CLI          84 tests

Total: 642 passing — 0 failures

Next: Phase 10 — Agent 5 RAG redesign

---

## File scope rule — apply to every task

- Only modify files explicitly listed in the prompt
- Stop and ask before touching any file not mentioned
- Stop and ask before adding any dependency to pyproject.toml
- Stop and ask before changing any pydantic model in core/contracts.py
- Stop and ask before deleting any existing file
- Stop and ask before modifying any existing test file (add new ones only)

---

## Claude Code guardrails

- Only make changes directly requested — no extra files, abstractions, or features
- Always scope to specific files with explicit paths — no global instructions without a path anchor
- For complex tasks: split into sequential prompts, not one giant request
- Never give a global search-and-replace without listing every file to change
- Human review triggers: deleting files, adding deps, changing contracts.py, schema changes

---

## Context window rule — applies every session

After every tool call, check context usage:
- At 70% → print "Context at ~70% — will pause at 80%" and continue
- At 80% → STOP. Print what completed, what stopped, wait for instruction
- At 90% → STOP absolutely. No exceptions. Wait for /compact or new session

---

## Hard invariants — never violate

1.  Never pass raw dicts between agents — always use pydantic models from core/contracts.py
2.  Never make external HTTP calls except to Jira API and GitHub API
3.  Never import a later-phase module into an earlier-phase module
4.  Never hardcode tokens — always read from environment variables or .env
5.  Never skip the halting_flag check before starting Phase 2
6.  Never generate tests for dead_code_paths from CodeQuality
7.  Never promote a skill version without updating config/skill_registry.yaml
8.  Never send run_history.json or skill files outside the local environment
9.  Never auto-apply a DEGRADED skill fix without human review + YAML version bump
10. The report is a Traceability report — never call it a SOX report in code or UI
11. ABCD Bank is fictional — never use real org names in code, config, or docs
12. Every generated test file must pass ast.parse() before being written to disk
13. Never call any LLM API directly — always use core/llm_provider.get_provider()
14. Never load skill YAML directly — always use core/skill_registry.get_registry()

---

## Quick orientation — what is done and where

core/
  contracts.py           DONE  ALL pydantic models — single source of truth
  jira_fetcher.py        DONE  Jira REST API v3 connector
  git_fetcher.py         DONE  GitHub REST API connector
  confidence_gate.py     DONE  Gate logic + HaltReport
  llm_provider.py        DONE  Ollama / Claude / OpenAI — abstract interface
  skill_registry.py      DONE  Versioned skill loader — all agents use this

agents/
  agent1/__init__.py     DONE  Jira quality checker (5 scoring components)
  agent2/__init__.py     DONE  Git intelligence orchestrator
  agent2/subsystems/
    ss1_dependency.py    DONE  AST dep graph + networkx cycle detection
    ss2_vulnerability.py DONE  pip-audit + OSV cache + allowlist
    ss3_quality.py       DONE  radon + bandit + AST quality signals
    ss4_signal.py        DONE  Component risk scorer + regulatory tag matching
  agent3/__init__.py     DONE  Reconciler — 4 gap types + reconciliation score
  agent4/__init__.py     DONE  Test case generator — pattern-first + LLM fallback
  agent5/__init__.py     NEXT  YAML rule matcher — scheduled for RAG redesign
  agent6/__init__.py     DONE  Test writer — pytest files with parametrize + fixtures
  agent7/__init__.py     DONE  Dispatcher — GitHub + Jira + report + file confirm

autoqa/
  run.py                 DONE  Top-level orchestrator — full pipeline wired
  cli.py                 DONE  run / setup / feedback / skills commands
  setup.py               DONE  7-step interactive wizard
  feedback.py            DONE  JUnit XML parser + pattern confidence scorer
  skill_monitor.py       DONE  DEGRADED / STALE / BROKEN detection

config/
  org_settings.yaml      DONE  Org + LLM + thresholds (ABCD Bank as reference)
  skill_registry.yaml    DONE  Active version per skill
  skills/
    regulatory_tags_core_v1.yaml  DONE  Universal: auth, SQL, async, uploads
    regulatory_tags_org_v1.yaml   NEXT  Banking rules — will become domain pack
    package_allowlist_v1.yaml     DONE  Approved packages
    test_patterns_v1.yaml         DONE  Agent 4 reuse library (6 seed patterns)

---

## Phase 10 — Agent 5 RAG redesign (next build)

Key decisions already made:
- Any knowledge source: PDF, Confluence, URL, Text, Word
- User-configurable vector store: Chroma (default), pgvector, FAISS
- Fallback chain: RAG (confidence >= 0.70) → YAML domain packs → LLM general reasoning
- Output contract unchanged: Agent5Output with DomainEdgeCase list
- New DomainEdgeCase fields: source_document, source_chunk, rag_confidence, generation_method
- New CLI: autoqa knowledge add / status / refresh / query
- Agent 6 and Agent 7 do not change — same input contract

Build order for Phase 10:
  Step 1  core/vector_store_provider.py  (Chroma + FAISS + pgvector)
  Step 2  core/document_provider.py      (PDF + Confluence + URL + Text)
  Step 3  core/knowledge_base.py         (orchestrator)
  Step 4  core/domain_reasoner.py        (LLM reasoning layer)
  Step 5  agents/agent5/__init__.py      (rewrite — RAG first, YAML fallback)
  Step 6  autoqa/knowledge.py            (CLI: add / status / refresh / query)
  Step 7  Update contracts.py            (add source_document, rag_confidence to DomainEdgeCase)
  Step 8  Update autoqa/setup.py         (add optional KB configuration step)
  Step 9  Tests

---

## Running tests

  pytest tests/unit/ -v              # full suite — 642 tests
  pytest tests/unit/ --tb=short      # short traceback on failure
  pytest tests/unit/test_agent3.py   # single file

No external services required. All HTTP calls are mocked.

---

## Environment setup

  cp .env.example .env    # fill in JIRA_BASE_URL, JIRA_PAT, GITHUB_PAT
  pip install -e ".[dev]"
  autoqa setup            # interactive wizard — configures LLM + org profile