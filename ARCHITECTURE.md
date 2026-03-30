# AutoQA Agent — Architecture Reference
> Read this file at the start of every Claude Code session before touching any code.

## What This Is
An on-premise AI-powered E2E test generation tool.
Input: Jira ticket URL + Git PR/branch URL.
Output: Runnable pytest files, GitHub PR comment, Jira subtasks, SOX audit report.
Constraint: 100% on-premise. Zero data egress. No external AI APIs (use Ollama locally).
Stack: Python 3.11+, asyncio, httpx, pydantic v2, pytest, networkx, radon, bandit, pip-audit.

---

## Two-Phase Architecture (HARD GATE between phases)

### Phase 1 — Validation & Intelligence
Runs first. Phase 2 does NOT start unless confidence_score >= 60.

  Agent1  →  Jira quality checker
  Agent2  →  Git repo intelligence (4 parallel sub-systems)
  Agent3  →  Reconciler (merges Agent1 + Agent2, detects gaps)
  Gate    →  Confidence scorer → proceed or halt+report

### Phase 2 — Generation & Dispatch
Only runs on gate pass.

  Agent4  →  Test case generator
  Agent5  →  Domain edge case engine (ABCD Bank banking rules)
  Agent6  →  Test writer (runnable pytest)
  Agent7  →  Output dispatcher (GitHub + Jira + SOX report + pytest files)

---

## Agent 2 — Four Sub-systems (run in parallel via asyncio)

### Sub-system 1: Dependency Graph
- AST parse changed files (ast stdlib)
- Import resolution + call graph tracing
- Transitive dependency traversal (networkx)
- Circular dep detection → halting_flag if in prod path
- SQL lineage via sqlglot
- Blast radius score per module
- Output: DependencyGraph pydantic model

### Sub-system 2: Vulnerability Scan
- Parse requirements.txt / pyproject.toml / setup.cfg
- pip-audit against OSV DB (local cache at config/osv_cache.json)
- Transitive vulnerability chain (uses dep graph from sub-system 1)
- Approved allowlist check (config/skills/package_allowlist_v1.yaml)
- Licence compliance scan
- SBOM delta vs last known clean state
- CVSS >= 9.0 → halting_flag. New package not on allow-list → warning.
- Output: VulnerabilityReport pydantic model

### Sub-system 3: Code Quality Signals
- radon → cyclomatic complexity (CC > 10 = priority flag for Agent4)
- bandit → security patterns (hardcoded secrets → halting_flag)
- coverage.py delta → uncovered paths
- Bare except detection, unsafe SQL patterns, missing type hints
- Output: CodeQuality pydantic model

### Sub-system 4: Component Signal
- Aggregates sub-systems 1-3 into ranked priority queue
- Risk score = (blast_radius * 0.30) + (vuln_severity * 0.25) + (complexity * 0.25) + (change_freq * 0.20)
- Regulatory tag matching via config/skills/ (resolved from config/skill_registry.yaml)
- Tags feed Agent5's domain edge case injection
- Output: ComponentSignal pydantic model

---

## Pydantic Output Contracts
Every agent produces a typed pydantic model. Source of truth: core/contracts.py.
Never pass raw dicts between agents. Always use the contract models.

---

## Confidence Gate Formula
confidence_score = (ticket_quality * 0.35) + (agent2_score * 0.30) + (reconciliation_score * 0.35)
Threshold: >= 60 → proceed. < 60 → halt + file HaltReport.

---

## Halting Flags vs Warnings (critical distinction)
HALTING FLAGS stop Phase 2:
  - CVSS >= 9.0 CVE in any dependency
  - Hardcoded secret found in diff (bandit B105/B106/B107)
  - Circular dependency in production code path
  - New package not on approved allowlist AND has any CVE
  - confidence_score < 60

WARNINGS let Phase 2 run but appear in report:
  - CC > 10 (high complexity)
  - Missing docstrings on changed functions
  - New package not on approved allowlist (no CVE)
  - Outdated but patched dependency
  - Missing type annotations

---

## Agent 5 — Domain Edge Case Rules
Regulatory tag → edge cases injected (core rules + org-specific overrides):
  *auth*, *token*           → expired token, missing header, wrong role, token replay
  *report*, *regulatory*    → month-end boundary, null date, timezone edge, missing mandatory field
  *kinesis*, *stream*       → duplication, out-of-order, poison pill, consumer lag
  *sql*, *query*, *athena*  → injection attempt, empty result, null column, partition skip
  *upload*, *ingest*        → empty file, wrong MIME, oversized, encoding error
  *risk*, *score*, *calc*   → NaN propagation, zero weights, negative inputs, missing fields
  *transaction*, *payment*  → org-specific: zero, negative, CTR threshold, currency mismatch
  *str*                     → org-specific: structuring detection
Rule sources (resolved via config/skill_registry.yaml):
  config/skills/regulatory_tags_core_v1.yaml  — generic patterns
  config/skills/regulatory_tags_org_v1.yaml   — org-specific overrides
  (append new rules to the appropriate skill file; bump version in skill_registry.yaml)

---

## File Naming Conventions
agents/agent{N}/__init__.py     → agent entry point, exposes run(input) -> OutputModel
agents/agent2/subsystems/       → ss1_dependency.py, ss2_vulnerability.py, ss3_quality.py, ss4_signal.py
core/contracts.py               → ALL pydantic models (single source of truth)
core/jira_fetcher.py            → Jira REST API v3 connector
core/git_fetcher.py             → GitHub REST API connector
core/confidence_gate.py         → gate logic + HaltReport
config/settings.py              → env vars, thresholds, paths
config/skill_registry.yaml      → active skill version per skill type
config/skills/                  → versioned skill YAML files
config/org_settings.yaml        → org-specific overrides (currency, region, etc.)
tests/unit/                     → one test file per module
tests/integration/              → end-to-end with real Jira+Git fixtures

---

## Build Order (follow this strictly)
Phase 0:  core/contracts.py → core/jira_fetcher.py → core/git_fetcher.py
Phase 1:  agents/agent2/subsystems/ss1_dependency.py
Phase 2:  agents/agent2/subsystems/ss2_vulnerability.py + ss3_quality.py (parallel)
Phase 3:  agents/agent2/subsystems/ss4_signal.py → agents/agent2/__init__.py
Phase 4:  agents/agent1/__init__.py
Phase 5:  agents/agent3/__init__.py → core/confidence_gate.py
Phase 6:  agents/agent4/__init__.py + agents/agent5/__init__.py
Phase 7:  agents/agent6/__init__.py
Phase 8:  agents/agent7/__init__.py
Phase 9:  CLI entrypoint (autoqa/cli.py)

---

## DO NOTs (never violate these)
- Never pass raw dicts between agents. Use pydantic models from contracts.py.
- Never make external HTTP calls except to Jira API and GitHub API.
- Never import from a later phase into an earlier phase (no circular agent imports).
- Never hardcode Jira/GitHub tokens. Always read from environment variables.
- Never skip the halting_flag check before starting Phase 2.
- Never generate tests for dead code paths (flagged in CodeQuality.dead_code_paths).
