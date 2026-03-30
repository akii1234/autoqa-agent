# AutoQA Agent — Claude Code Session Guide

> Read this file at the start of every session. Then read ARCHITECTURE.md for full design detail.

## What this repo is
An on-premise AI-powered E2E test generation tool.
Input: Jira ticket URL + GitHub PR URL.
Output: pytest files, GitHub PR comment, Jira subtasks, SOX audit report.
Constraint: 100% on-premise. Zero data egress. No external AI APIs.

## Quick orientation
```
core/contracts.py       ← ALL pydantic models. Read this first when touching any agent.
core/jira_fetcher.py    ← Jira REST API connector (DONE)
core/git_fetcher.py     ← GitHub REST API connector (DONE)
core/confidence_gate.py ← Gate logic (DONE)
agents/agent1/          ← DONE
agents/agent2/          ← DONE (ss1–ss4 complete)
agents/agent3/          ← NOT YET IMPLEMENTED
agents/agent4/          ← NOT YET IMPLEMENTED
agents/agent5/          ← NOT YET IMPLEMENTED
agents/agent6/          ← NOT YET IMPLEMENTED
agents/agent7/          ← NOT YET IMPLEMENTED
config/skills/          ← Versioned skill YAMLs (regulatory_tags_core, regulatory_tags_org, package_allowlist)
config/skill_registry.yaml ← Active skill version per skill type
config/org_settings.yaml   ← Org-specific overrides (currency, region, Jira project keys)
```

## Build order — always follow this
Phase 0 ✓  core/contracts.py, jira_fetcher.py, git_fetcher.py, confidence_gate.py
Phase 1 →  agents/agent2/subsystems/ss1_dependency.py   ← START HERE
Phase 2 →  ss2_vulnerability.py + ss3_quality.py
Phase 3 →  ss4_signal.py → agents/agent2/__init__.py
Phase 4 →  agents/agent1/__init__.py
Phase 5 →  agents/agent3/__init__.py
Phase 6 →  agents/agent4/__init__.py + agents/agent5/__init__.py
Phase 7 →  agents/agent6/__init__.py → agents/agent7/__init__.py
Phase 8 →  core/skill_registry.py + autoqa/skill_monitor.py
Phase 9 →  autoqa feedback CLI command

## Current phase: Phase 5 — agents/agent3/__init__.py

## Hard rules — never break these
1. Never pass raw dicts between agents. Always use pydantic models from core/contracts.py.
2. Never make external HTTP calls except Jira API and GitHub API.
3. Never skip the halting_flag check before Phase 2.
4. Never generate tests for modules in CodeQuality.dead_code_paths.
5. Never hardcode tokens — always read from env vars.
6. Never import a later-phase module into an earlier-phase module.
7. Never promote a skill version without updating config/skill_registry.yaml.
8. Never send run_history.json or skill files outside the local environment.

## Agent design docs
Each agent has a `.md` file in `.claude/agents/` with algorithm, decision rules,
and output contract. Read the relevant `.md` before implementing any agent.

## Running tests
```bash
pytest tests/unit/ -v                    # unit tests (all should pass now)
pytest tests/unit/test_jira_fetcher.py   # single file
```

## Environment setup
```bash
cp .env.example .env    # then fill in JIRA_BASE_URL, JIRA_PAT, GITHUB_PAT
pip install -e ".[dev]"
```
