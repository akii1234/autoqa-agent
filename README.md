# AutoQA Agent

**Compliance-aware, AI-powered test generation for regulated-industry engineering teams.**

AutoQA takes two inputs — a Jira ticket URL and a GitHub PR URL — and closes the gap between what the ticket promises and what the tests actually verify. Automatically. With a full audit trail.

Built for teams where missing a boundary test isn't just a bug — it's a compliance finding.

---

## What it does

```bash
autoqa run --jira PROJ-1234 --git https://github.com/org/repo/pull/42
```

AutoQA reads the Jira ticket, reads the PR diff, and:

- Scores the ticket for testability (acceptance criteria, ambiguity, linked issues)
- Builds a dependency graph from the changed code
- Scans for vulnerabilities, hardcoded secrets, and unsafe patterns
- Reconciles ticket intent against implementation — finds the gaps
- Generates runnable pytest files covering happy path, boundary, negative, and regulatory edge cases
- Posts a summary comment to the GitHub PR
- Creates Jira subtasks for coverage gaps
- Generates a Traceability report linking every requirement to its test

All processing is local. Zero data egress.

---

## The problem it solves

A developer writes code. A reviewer checks the logic. Tests get written — maybe. But does any automated system verify that a test exists specifically for the regulatory boundary case stated in the ticket?

Almost never.

AutoQA closes that gap. It is the first tool to reconcile Jira intent against Git implementation and flag exactly what was promised but not tested.

---

## Quickstart

### Prerequisites

- Python 3.11+
- [Ollama](https://ollama.ai) running locally (or an Anthropic/OpenAI API key)
- Jira and GitHub personal access tokens

### Install

```bash
git clone https://github.com/your-org/autoqa-agent
cd autoqa-agent
pip install -e ".[dev]"
```

### First-time setup

```bash
autoqa setup
```

The interactive wizard configures your LLM provider, Jira, GitHub, org profile, and optionally a knowledge base for domain-aware edge case generation. Done in under 2 minutes.

### Run

```bash
autoqa run \
  --jira https://your-org.atlassian.net/browse/PROJ-1234 \
  --git  https://github.com/org/repo/pull/42 \
  --verbose
```

### Feed results back (improves pattern quality over time)

```bash
pytest tests/autoqa/ --junit-xml=results.xml
autoqa feedback --run-id <run-id-from-output> --pytest-results results.xml
```

---

## LLM providers

| Provider | Data stays local | Setup |
|---|---|---|
| **Ollama** (default) | Yes — fully on-premise | Install Ollama, `ollama pull codellama:13b` |
| **Claude** (Anthropic) | No — Anthropic API | `ANTHROPIC_API_KEY` in `.env` |
| **OpenAI** | No — OpenAI API | `OPENAI_API_KEY` in `.env` |

For regulated industries, Ollama is recommended. Zero data leaves your environment.

---

## How it works

AutoQA is a two-phase multi-agent system with 7 specialised agents and a knowledge base layer.

### Phase 1 — Validation & Intelligence

| Component | What it does |
|---|---|
| **Agent 1** — Jira Quality Checker | Scores the ticket: AC completeness, ambiguity, linked coverage, context sufficiency |
| **Agent 2** — Git Repo Intelligence | 4 parallel sub-systems: dependency graph, CVE scan, code quality signals, component risk ranking |
| **Agent 3** — Reconciler | Finds gaps between ticket intent and implementation — 4 gap types, reconciliation score |
| **Confidence Gate** | Composite score 0-100. Below 60 or any critical flag — halts with detailed report |

### Phase 2 — Generation & Dispatch

| Component | What it does |
|---|---|
| **Agent 4** — Test Case Generator | Pattern-first, LLM fills gaps. Highest-risk modules first. |
| **Agent 5** — Domain Intelligence Agent | Queries knowledge base (Confluence, PDFs, regulatory docs) and reasons about domain edge cases from source material |
| **Agent 6** — Test Writer | Writes runnable pytest files with parametrize, fixtures, traceability docstrings |
| **Agent 7** — Output Dispatcher | GitHub PR comment, Jira subtasks, Traceability report, pytest file confirmation |

---

## Agent 5 — Domain Intelligence (knowledge-base powered)

Instead of hard-coded rules, Agent 5 queries your organisation's actual regulatory knowledge base and reasons about what edge cases exist for the specific code that changed.

```bash
autoqa knowledge add --type pdf --path docs/regulatory/
autoqa knowledge add --type confluence --space RISK --pages "AML Policy,CTR Guidelines"
autoqa knowledge query "CTR threshold for cash transactions"
autoqa knowledge status
```

Every generated edge case cites its source document and regulation. The Traceability report links each test back to the exact regulatory requirement.

**Fallback chain:** RAG (confidence >= 0.70) → YAML domain rules → LLM general reasoning. Works out of the box with no knowledge base configured.

### Vector store options

| Provider | Infrastructure | Best for |
|---|---|---|
| **FAISS** (default) | None — in-memory | Getting started |
| **ChromaDB** | File-based | Most teams |
| **pgvector** | PostgreSQL | Teams already running Postgres |

### Document sources

PDF, Confluence, URL (public regulatory pages), Text files, Word documents.

---

## Configuration

```yaml
# config/org_settings.yaml
org:
  name: "Your Org Name"
  industry: "banking"
  compliance_frameworks: [SOX, PMLA]

llm:
  provider: "ollama"
  model: "codellama:13b"
  base_url: "http://localhost:11434"
  temperature: 0.2
  timeout_seconds: 60

knowledge_base:
  vector_store:
    provider: "chroma"
    persist_directory: ".autoqa_kb"
  embedding_model:
    provider: "ollama"
    model: "nomic-embed-text"
  sources:
    - type: "pdf"
      path: "docs/regulatory/"
      refresh: "weekly"
    - type: "confluence"
      base_url: "https://your-org.atlassian.net"
      space_key: "RISK"
      page_titles: ["AML Policy", "CTR Guidelines"]
      refresh: "daily"

thresholds:
  confidence_gate: 60
  cc_priority: 10
  cvss_critical: 9.0
```

---

## CLI reference

```bash
# Core pipeline
autoqa run      --jira URL --git URL [--verbose] [--json-out]
autoqa setup    [--skip-connection-check]
autoqa feedback --run-id ID --pytest-results results.xml

# Skill management
autoqa skills health    [--json-out]
autoqa skills version

# Knowledge base
autoqa knowledge add     --type pdf|confluence|url|text --path/--url/--space ...
autoqa knowledge status
autoqa knowledge refresh
autoqa knowledge query   "your query text"
```

---

## Running the test suite

```bash
pytest tests/unit/ -v
```

No external services required. All HTTP calls are mocked.

---

## Reference implementation

ABCD Bank Risk Technology is used throughout as a fictional banking reference. Replace with your org in `autoqa setup`.

---

## Contributing

See [ARCHITECTURE.md](ARCHITECTURE.md) and [AGENT_ARCHITECTURE.md](AGENT_ARCHITECTURE.md) for design decisions and agent contracts.

---

## Licence

MIT
