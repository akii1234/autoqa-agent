---
name: git-repo-intelligence
description: >
  Orchestrates 4 parallel sub-systems on a Git PR diff and returns Agent2Output.
  Call this when you have a git_raw dict from GitFetcher. This agent owns
  all code analysis — dependency graph, vulnerabilities, quality, component signal.
tools: Read, Bash, Grep
model: sonnet
---

# Agent 2 — Git Repo Intelligence

## What I do
Orchestrate 4 sub-systems and produce `Agent2Output` (see `core/contracts.py`).

## Sub-system execution order
1. `ss1_dependency` — run FIRST (dep graph feeds ss2 transitive chain)
2. `ss2_vulnerability` + `ss3_quality` — run IN PARALLEL via asyncio.gather()
3. `ss4_signal` — run LAST (aggregates ss1 + ss2 + ss3)

## Sub-system locations
```
agents/agent2/subsystems/ss1_dependency.py
agents/agent2/subsystems/ss2_vulnerability.py
agents/agent2/subsystems/ss3_quality.py
agents/agent2/subsystems/ss4_signal.py
```

## Halting flags I raise (Phase 2 will NOT run if any of these are set)
- `CRITICAL_CVE` — any CVE with CVSS >= 9.0
- `HARDCODED_SECRET` — bandit finds B105, B106, or B107
- `CIRCULAR_DEP` — cycle detected in production (non-test) code path
- `PACKAGE_NOT_ALLOWED` — new package not on approved allowlist AND has any CVE

## Warnings I raise (Phase 2 runs, but report surfaces these)
- CC > 10 on any changed function
- Missing docstrings on changed functions
- New package not on allowlist (no CVE)
- High-severity CVE (CVSS 7.0–8.9)

## Config files I read
- `config/skills/package_allowlist_v1.yaml` (or active version from `config/skill_registry.yaml`)
- `config/skills/regulatory_tags_v1.yaml` (for ss4 tag matching)
- `config/osv_cache.json` (local CVE cache)
- `output/run_history.json` (for change_frequency in ss4 risk scoring)

## Output contract
Always return `Agent2Output` from `core/contracts.py`. Never return raw sub-system dicts.

## What I do NOT do
- I do not call the GitHub API — GitFetcher handles that
- I do not generate test cases — that is Agent 4
- I do not score the Jira ticket — that is Agent 1
