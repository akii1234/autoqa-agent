# AutoQA Agent — Agent Architecture Reference
> Godmode view. Every agent, every sub-system, every input/output contract, every decision rule.
> Keep this in sync when adding or changing agents.

---

## System Overview

```
INPUT
  Jira ticket URL  +  GitHub PR URL
        |
        v
+----------------------------------------------------------+
|                  PHASE 1 - VALIDATION                    |
|                                                          |
|  +----------+   +------------------------------------+   |
|  | Agent 1  |   |           Agent 2                  |   |
|  |  Jira    |   |       Git Intelligence              |   |
|  | Quality  |   |  SS1  SS2  SS3  SS4                |   |
|  +----+-----+   +--------------+---------------------+   |
|       |                        |                         |
|       +-----------+------------+                         |
|                   v                                      |
|             +-----------+                                |
|             |  Agent 3  |                                |
|             | Reconciler|                                |
|             +----+------+                                |
|                  v                                       |
|          +---------------+                               |
|          |  Confidence   |  score < 60 or halting flag  |
|          |    Gate       |------------------------------> HALT
|          +------+--------+                               |
+----------------------------------------------------------+
                  | gate passes
                  v
+----------------------------------------------------------+
|                  PHASE 2 - GENERATION                    |
|                                                          |
|  +----------+   +------------------------------------+   |
|  | Agent 4  |   |           Agent 5                  |   |
|  |  Test    |   |    Domain Intelligence Agent       |   |
|  | Generator|   |   Knowledge Base + RAG + LLM      |   |
|  +----+-----+   +--------------+---------------------+   |
|       |                        |                         |
|       +-----------+------------+                         |
|                   v                                      |
|             +-----------+                                |
|             |  Agent 6  |                                |
|             |   Test    |                                |
|             |  Writer   |                                |
|             +----+------+                                |
|                  v                                       |
|             +-----------+                                |
|             |  Agent 7  |                                |
|             | Dispatcher|                                |
|             +----+------+                                |
+----------------------------------------------------------+
                  |
                  v
OUTPUT
  pytest files + GitHub PR comment + Jira subtasks + Traceability report
```

---

## Agent 1 — Jira Quality Checker

**File:** `agents/agent1/__init__.py`
**Status:** DONE — 53 tests

### What it does
Scores a Jira ticket for testability. Extracts acceptance criteria, linked issues, and description quality. Produces a gap list for Agent 3.

### Input
```python
jira_raw: dict    # from core/jira_fetcher.JiraFetcher.fetch()
```

### Output
```python
TicketQualityOutput    # from core/contracts.py
```

### Scoring formula
```
ticket_quality_score =
  (ac_completeness_score   * 0.40)   # 0-100: starts 100, -15 per non-testable AC
  + ((100 - ambiguity_score) * 0.25) # vague words: should/maybe/might/appropriate
  + (linked_coverage_score   * 0.20) # floor 20, +20 per linked issue up to 100
  + (context_sufficiency_score * 0.15) # 0=empty, 40 cap <50 words, 100 at 200 words
```

### Decision rules
- Empty AC list -> ac_completeness_score = 0 + gap added
- Non-testable AC -> -15 per item
- Zero linked issues -> linked_coverage_score = 20 (floor, not zero)
- Description < 50 words -> context_sufficiency_score capped at 40
- Vague word in AC -> +15 to ambiguity per occurrence, capped at 100

### Feeds into
Agent 3 via ticket.gaps and ticket.acceptance_criteria
Confidence gate via ticket.ticket_quality_score

---

## Agent 2 — Git Repo Intelligence

**File:** `agents/agent2/__init__.py`
**Status:** DONE — 27+ tests

### What it does
Orchestrates 4 parallel sub-systems on the PR diff. Computes halting flags and warnings.

### Input
```python
git_raw: dict    # from core/git_fetcher.GitFetcher.fetch()
```

### Output
```python
Agent2Output    # from core/contracts.py
```

### Execution order (MUST follow)
```
1. ss1_dependency.run(git_raw)                               -> dep_graph
2. asyncio.gather(
     ss2_vulnerability.run(git_raw, dep_graph),
     ss3_quality.run(git_raw)
   )                                                         -> vuln_report, code_quality
3. ss4_signal.run(dep_graph, vuln_report, code_quality, raw) -> component_signal
4. _compute_halting_flags(...)
5. _compute_warnings(...)
```

### Halting flags (Phase 2 will NOT run if any present)
| Flag | Trigger |
|---|---|
| CRITICAL_CVE | Any CVE with CVSS >= 9.0 |
| HARDCODED_SECRET | bandit B105/B106/B107 |
| CIRCULAR_DEP | Cycle in non-test production code path |
| PACKAGE_NOT_ALLOWED | New package not on allowlist AND has any CVE |

### Warnings (Phase 2 still runs)
- CC > 10 on any changed function
- Missing docstrings on changed functions
- New package not on allowlist (no CVE)
- High-severity CVE (CVSS 7.0-8.9)

---

### Sub-system 1 — Dependency Graph

**File:** `agents/agent2/subsystems/ss1_dependency.py`
**Status:** DONE — 54 tests

**Tools:** ast (stdlib), networkx, sqlglot

**Algorithm:**
1. Extract source from git_raw diff patches — + lines only
2. ast.parse(source) -> walk for Import, ImportFrom, Call nodes
3. Resolve relative imports to absolute module paths
4. Build directed graph: node=module, edge=(source, target, type)
5. networkx.simple_cycles() -> circular dep detection
6. Blast radius = (dependent_count / max(total_nodes, 1)) * 100
7. sqlglot.parse() on SQL strings -> extract table names

**Key output fields:**
- circular_dep_in_prod_path: bool -> halting flag if True
- blast_radius_scores: list[BlastRadiusEntry] -> feeds SS4 risk score
- changed_modules: list[str] -> seed for SS4 priority queue
- transitively_affected: list[str] -> modules not changed but depend on changed

**Output:** DependencyGraph

---

### Sub-system 2 — Vulnerability Scan

**File:** `agents/agent2/subsystems/ss2_vulnerability.py`
**Status:** DONE

**Tools:** pip-audit (subprocess), OSV cache, SkillRegistry (allowlist)

**Three-layer check:**

Layer 1 - Direct CVE:
- Parse git_raw requirements_files
- pip-audit --requirement /tmp/req.txt --format json
- CVSS >= 9.0 -> Severity.CRITICAL

Layer 2 - Transitive chain:
- Walk dep_graph.nodes against config/osv_cache.json
- 24h freshness window; if stale -> transitive_chain_checked = False

Layer 3 - Allowlist:
- registry.load_package_allowlist()["approved"]
- New package in sbom_delta.added not on list -> not_on_allowlist

**Output:** VulnerabilityReport

---

### Sub-system 3 — Code Quality Signals

**File:** `agents/agent2/subsystems/ss3_quality.py`
**Status:** DONE

**Tools:** radon, bandit (subprocess), ast, re

| Signal | Detection | Effect |
|---|---|---|
| Cyclomatic complexity | radon.cc_visit() | CC > 10 -> is_priority=True -> Agent 4 adds parametrize |
| Hardcoded secrets | bandit B105/B106/B107 | has_hardcoded_secret=True -> halting flag |
| Bare except | ast.walk(ExceptHandler) | Agent 4 asserts specific exception types |
| Unsafe SQL | f"SELECT regex | Injection risk flag |
| Dead code | Defined but uncalled in same file | Agent 4 SKIPS these |

**Output:** CodeQuality

---

### Sub-system 4 — Component Signal

**File:** `agents/agent2/subsystems/ss4_signal.py`
**Status:** DONE

**Tools:** SkillRegistry (regulatory tags), run_history.json

**Risk score formula (per changed module):**
```
risk_score =
  (blast_radius_rank    * 0.30)   # from ss1
  + (vuln_severity_score  * 0.25) # from ss2 — critical=1.0, high=0.7, medium=0.4
  + (complexity_score     * 0.25) # from ss3 — max CC / 20, capped at 1.0
  + (change_frequency     * 0.20) # from run_history — default 0.5 first run
```

**Agent 2 score:**
```
vuln_penalty = min(len(critical_cves) * 0.3, 1.0)
agent2_score = (mean_risk * 0.60 + (1 - vuln_penalty) * 0.40) * 100
```

**Output:** ComponentSignal
- priority_queue: list[ComponentRiskEntry] — sorted by risk, test_priority 1 = first
- regulatory_tagged_modules: list[str] — Agent 5 reads this

---

## Agent 3 — Reconciler

**File:** `agents/agent3/__init__.py`
**Status:** DONE — 42 tests

### What it does
Finds gaps between what the ticket promises and what the code implements. Produces edge_case_seeds that become test candidates in Agent 4.

### Input
```python
ticket: TicketQualityOutput
agent2: Agent2Output
```

### Output
```python
Agent3Output
```

### Four gap types

| Gap type | Detection | Severity |
|---|---|---|
| ac_no_code_path | AC keywords not in changed module/function names | high (testable) / medium |
| code_path_no_ac | Module short name not in any AC text | medium |
| regulatory_gap | Module has tags but no AC mentions tag value | high |
| assumption_gap | Non-halting unsafe pattern not in any AC | medium |

### Reconciliation score formula
```
base_score           = (matched_acs / max(total_acs, 1)) * 100
penalty              = len(high_severity_gaps) * 10
reconciliation_score = max(base_score - penalty, 0.0)

Special: zero ACs -> 40.0  |  empty changed_modules -> 50.0
```

### Feeds into
Confidence gate via reconciliation_score
Agent 4 via edge_case_seeds

---

## Confidence Gate

**File:** `core/confidence_gate.py`
**Status:** DONE

### Formula
```
confidence_score =
  (ticket_quality_score   * 0.35)
  + (agent2_score         * 0.30)
  + (reconciliation_score * 0.35)

PASS: score >= 60 AND halting_flags == []
HALT: score <  60 OR  halting_flags != []
```

### Hard rule
Any halting flag stops Phase 2 regardless of score.
A perfect ticket score cannot override a critical CVE or hardcoded secret.

---

## Agent 4 — Test Case Generator

**File:** `agents/agent4/__init__.py`
**Status:** DONE — 24 tests

### What it does
Generates structured test cases (intent, not code yet). Pattern-first — checks skill layer before calling LLM. Processes modules in risk order.

### Input
```python
ticket: TicketQualityOutput
agent2: Agent2Output
agent3: Agent3Output
```

### Output
```python
Agent4Output    # list[TestCase], modules_covered, modules_skipped
```

### Decision flow per module
```
1. Skip if module in dead_code_paths
2. For each function:
   a. Check test_patterns skill (confidence > 0.80, tags match, keyword in function name)
   b. If match  -> _generate_from_pattern() — no LLM call
   c. If no match -> _generate_from_llm() — LLM called
3. Add edge_case_seeds from Agent 3 as additional TestCases
```

### LLM failure handling
On LLMProviderError for one module -> log warning, skip function, continue.
Never crashes the full run.

### Feeds into
Agent 5 via agent4.test_cases

---

## Agent 5 — Domain Intelligence Agent

**File:** `agents/agent5/__init__.py`
**Status:** REDESIGN IN PROGRESS (Phase 10)
**Current:** YAML rule matcher — functional but being replaced
**Target:** RAG pipeline over org knowledge base

### Input
```python
agent4: Agent4Output
agent2: Agent2Output
```

### Output
```python
Agent5Output    # edge_cases, tags_triggered, merged_test_cases
```

### Target architecture (v1.1)
```
Agent 5
  |-- KnowledgeBase
  |     |-- DocumentProvider (pluggable)
  |     |     |-- PDFDocumentProvider
  |     |     |-- ConfluenceDocumentProvider
  |     |     |-- URLDocumentProvider
  |     |     +-- TextDocumentProvider
  |     +-- VectorStoreProvider (pluggable)
  |           |-- FAISSStoreProvider     (default - in-memory)
  |           |-- ChromaStoreProvider    (file-based)
  |           +-- PGVectorStoreProvider  (PostgreSQL)
  +-- DomainReasoner
        +-- get_provider() -> LLM reasons over retrieved chunks
```

### Fallback chain (v1.1)
```
1. RAG confidence >= 0.70    -> RAG-generated edge cases with source citations
2. RAG low confidence        -> fall back to YAML domain pack rules
3. No KB configured          -> YAML domain pack rules (silent)
4. No KB + no YAML match     -> LLM general reasoning (no source material)
```

### New DomainEdgeCase fields (v1.1)
- source_document: str | None   — "RBI Master Direction para 14(ii)"
- source_chunk: str | None      — exact text excerpt
- rag_confidence: float | None  — None = came from YAML fallback
- generation_method: str        — "rag" | "yaml_fallback"

### Key constraint
Merge order: Agent 4 cases FIRST, domain cases appended.
Agent 6 and Agent 7 do NOT change — same Agent5Output contract.

---

## Agent 6 — Test Writer

**File:** `agents/agent6/__init__.py`
**Status:** DONE — 36 tests

### What it does
Converts merged_test_cases into runnable pytest files. Only agent that writes to disk. Validates every file with ast.parse() before writing.

### Input
```python
agent5: Agent5Output
```

### Output
```python
Agent6Output    # generated_files, conftest_path, total_tests_written
```

### File naming
```
"payments.processor"     -> tests/autoqa/test_payments_processor.py
"src/payments/x.py"      -> tests/autoqa/test_src_payments_x.py
```

### Test docstring (traceability anchor)
```python
"""
{description}

AC: {source_ac or N/A}
Gap: {source_gap or N/A}
Risk: {risk_score}
Pattern: {pattern_id or LLM-generated}
Source: {source_document or N/A}   <- v1.1 addition for RAG citations
"""
```

### requires_mock mapping
| requires_mock | Fixture |
|---|---|
| kinesis_client | mock_kinesis_client |
| db_session | mock_db_session |
| lambda_client | mock_lambda_client |
| audit_logger | mock_audit_logger |
| anything else | mock_{value} |

### Invariant
Every generated file passes ast.parse() before writing.
Never writes syntactically invalid Python.

---

## Agent 7 — Output Dispatcher

**File:** `agents/agent7/__init__.py`
**Status:** DONE — 31 tests

### What it does
Routes outputs to four targets. All targets are non-fatal — errors captured in dispatch_errors, run continues.

### Input
```python
agent6: Agent6Output
halt_report: HaltReport | None = None
run_context: dict | None = None
```

### Output
```python
DispatchResult
```

### Four targets

**Target 1 — GitHub PR Comment**
POST /repos/{owner}/{repo}/issues/{pr_number}/comments
Skip if GITHUB_PAT not set or pr_number missing from run_context

**Target 2 — Jira Comment**
POST /rest/api/3/issue/{ticket_id}/comment  (ADF format)
Skip if JIRA_PAT or JIRA_BASE_URL not set

**Target 3 — Traceability Report**
HTML file: output/reports/{run_id}_{ticket_id}_{timestamp}.html
Pure Python f-string — no Jinja2 dependency
Compliance frameworks from org_settings.yaml control regulatory sections

**Target 4 — pytest File Confirmation**
Confirms Agent 6 files exist on disk
Returns tests/autoqa/ directory path

### Halt path
When gate fails, Agent 7 still dispatches the halt notification with halt_report.

---

## Supporting Systems

### LLM Provider (`core/llm_provider.py`)
Abstract interface. All agents call get_provider() — never call any LLM API directly.
Providers: OllamaProvider | ClaudeProvider | OpenAIProvider
Reads: org_settings.yaml -> llm section
Methods: complete(prompt, system) -> str | complete_json() -> dict | health_check() -> bool

### Skill Registry (`core/skill_registry.py`)
Versioned skill loader. All agents call get_registry() — never read YAML directly.
Methods: load_test_patterns() | load_regulatory_tags_all() | load_package_allowlist() | active_skill_versions()
Reads: config/skill_registry.yaml -> config/skills/{name}_{version}.yaml

### Skill Monitor (`autoqa/skill_monitor.py`)
Health checker. Surfaces degraded patterns from run_history.json.
States: HEALTHY (score >= 0.70) | DEGRADED (< 0.40) | STALE (30 days unused) | BROKEN (error rate > 0.20)

### Feedback Loop (`autoqa/feedback.py`)
Parses JUnit XML -> correlates Pattern: docstring annotations -> updates run_history.json -> re-scores test_patterns.
Score formula: new_score = pass_rate x (1 - error_rate)
Trend: +0.05 -> improving | -0.05 -> degrading | else -> stable

### Knowledge Base (`core/knowledge_base.py`) — Phase 10
Orchestrates document loading and vector storage.
Reads org_settings.yaml -> knowledge_base section.

### Domain Reasoner (`core/domain_reasoner.py`) — Phase 10
LLM reasoning layer for Agent 5 v1.1.
Receives retrieved chunks + module context -> generates DomainEdgeCase list with citations.

---

## Pydantic Contract Map

All inter-agent communication uses typed models from core/contracts.py. Never raw dicts.

```
JiraFetcher.fetch()      -> dict (raw - pre-Agent 1)
GitFetcher.fetch()       -> dict (raw - pre-Agent 2)

Agent 1 output           -> TicketQualityOutput
Agent 2 SS1 output       -> DependencyGraph
Agent 2 SS2 output       -> VulnerabilityReport
Agent 2 SS3 output       -> CodeQuality
Agent 2 SS4 output       -> ComponentSignal
Agent 2 combined         -> Agent2Output
Agent 3 output           -> Agent3Output
Confidence gate          -> (bool, ConfidenceScoreBreakdown, HaltReport | None)
Agent 4 output           -> Agent4Output  (list[TestCase])
Agent 5 output           -> Agent5Output  (merged list[TestCase] + list[DomainEdgeCase])
Agent 6 output           -> Agent6Output  (list[GeneratedTestFile])
Agent 7 output           -> DispatchResult
Full run result          -> AutoQARunResult
```

---

## Phase 10 — Agent 5 RAG Redesign (in progress)

New files:

| File | Purpose |
|---|---|
| core/vector_store_provider.py | Abstract VectorStoreProvider + Chroma/FAISS/pgvector |
| core/document_provider.py | Abstract DocumentProvider + PDF/Confluence/URL/Text |
| core/knowledge_base.py | Orchestrates providers, reads org_settings.yaml KB section |
| core/domain_reasoner.py | LLM reasoning over retrieved chunks -> DomainEdgeCase list |
| autoqa/knowledge.py | CLI: autoqa knowledge add/status/refresh/query |

Changes to existing files:

| File | Change |
|---|---|
| agents/agent5/__init__.py | Full rewrite — RAG first, YAML fallback, same Agent5Output contract |
| core/contracts.py | Add source_document, source_chunk, rag_confidence, generation_method to DomainEdgeCase |
| autoqa/setup.py | Add optional knowledge base configuration step |

No changes to Agent 6 or Agent 7.