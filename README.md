# AutoQA Agent

**Compliance-aware, AI-powered test generation for regulated-industry engineering teams.**

AutoQA takes two inputs — a Jira ticket URL and a GitHub PR URL — and closes the gap between what the ticket promises and what the tests actually verify. Automatically. With a full audit trail.

Built for teams where missing a boundary test isn't just a bug — it's a compliance finding.

---

## What it does

```
autoqa run --jira PROJ-1234 --git https://github.com/org/repo/pull/42
```

AutoQA reads the Jira ticket, reads the PR diff, and:

- Scores the ticket for testability (acceptance criteria, ambiguity, linked issues)
- Builds a dependency graph from the changed code
- Scans for vulnerabilities, hardcoded secrets, unsafe patterns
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

The interactive wizard configures your LLM provider, Jira, GitHub, and org profile in under 2 minutes. Config is written to `config/org_settings.yaml` and `.env`.

### Run

```bash
autoqa run \
  --jira https://your-org.atlassian.net/browse/PROJ-1234 \
  --git  https://github.com/org/repo/pull/42 \
  --verbose
```

### Feed results back (optional — improves pattern quality over time)

```bash
pytest tests/autoqa/ --junit-xml=results.xml
autoqa feedback --run-id <run-id-from-output> --pytest-results results.xml
```

---

## LLM providers

AutoQA works with any of these — configure once during `autoqa setup`:

| Provider | Data stays local | Setup |
|---|---|---|
| **Ollama** (default) | Yes — fully on-premise | Install Ollama, `ollama pull codellama:13b` |
| **Claude** (Anthropic) | No — Anthropic API | `ANTHROPIC_API_KEY` in `.env` |
| **OpenAI** | No — OpenAI API | `OPENAI_API_KEY` in `.env` |

For regulated industries (banking, healthcare, government), Ollama is recommended. Zero data leaves your environment.

---

## How it works

AutoQA is a two-phase multi-agent system.

### Phase 1 — Validation & Intelligence

Four agents run before any test is generated:

| Agent | What it does |
|---|---|
| **Agent 1** | Scores the Jira ticket: AC completeness, ambiguity, linked coverage |
| **Agent 2** | Analyses the PR: dependency graph, CVE scan, code quality, component risk |
| **Agent 3** | Reconciles ticket intent vs implementation — finds the gaps |
| **Confidence gate** | Scores 0–100. Below 60 or any critical flag → halts with a report |

The gate prevents test generation on top of bad inputs. A critical CVE, a hardcoded secret, or a ticket with zero acceptance criteria will halt the run and tell you exactly what to fix.

### Phase 2 — Generation & Dispatch

Only runs when the gate passes:

| Agent | What it does |
|---|---|
| **Agent 4** | Generates test cases — pattern-first, LLM fills gaps |
| **Agent 5** | Injects domain-specific edge cases from your org's regulatory config |
| **Agent 6** | Writes runnable pytest files with parametrize, fixtures, SOX-style docstrings |
| **Agent 7** | Dispatches to GitHub PR, Jira, Traceability report |

---

## Configuration

### org_settings.yaml

Everything industry-specific lives here:

```yaml
org:
  name: "Your Org Name"
  industry: "banking"                    # banking | healthcare | fintech | insurance
  compliance_frameworks: [SOX, PMLA]    # drives Traceability report sections

reporting:
  currency: "USD"
  ctr_threshold: 10000                  # regulatory threshold for CTR edge cases
  report_header: "AutoQA Agent"

thresholds:
  confidence_gate: 60                   # raise to require better tickets
  cc_priority: 10                       # cyclomatic complexity flag threshold
  cvss_critical: 9.0                    # CVE severity that halts the run

llm:
  provider: "ollama"                    # ollama | claude | openai
  model: "codellama:13b"
  base_url: "http://localhost:11434"
  temperature: 0.2
  timeout_seconds: 60
```

### Regulatory edge cases

Domain-specific edge cases live in `config/skills/regulatory_tags_org_v1.yaml`. AutoQA ships with patterns for common banking scenarios (CTR thresholds, AML, SOX reporting boundaries). Add your own:

```yaml
rules:
  - pattern: "*your_module*"
    tags: [SOX]
    edge_cases:
      - description: "Your custom edge case"
        inputs: { field: value }
        expected: "Expected behaviour"
        rule_ref: "YOUR_RULE_001"
```

---

## CLI reference

```bash
autoqa run     --jira URL --git URL [--verbose] [--json-out]
autoqa setup   [--skip-connection-check]
autoqa feedback --run-id ID --pytest-results results.xml
autoqa skills health   [--json-out]
autoqa skills version
```

---

## Output

### Generated pytest files (`tests/autoqa/`)

```python
def test_payment_processor_boundary_ctr_abc123(mock_audit_logger):
    """
    Verify behaviour at CTR threshold boundary [at_threshold]

    AC: Given amount >= 10L, then CTR flag must be raised
    Risk: 87.3
    Pattern: threshold_boundary_check
    """
    # Arrange
    # TODO: set up payments.processor.process_payment with scenario inputs

    # Act
    # TODO: call process_payment(amount=1000000.00)

    # Assert
    # TODO: verify CTR flag raised
    pass
```

Tests are scaffolded — you fill in the implementation. The structure, parametrize decorators, fixture injection, and docstring annotations are generated automatically.

### Traceability report

An HTML audit trail per run linking every requirement to its code path, test, and gap. Satisfies SOX, HIPAA, PCI-DSS, and ISO 27001 evidence requirements without manual assembly.

### Confidence gate halt report

When the gate fails, AutoQA tells you exactly what to fix:

```
⚠  HALTED — Phase 2 did not run
Reasons: ['low_confidence_score']

Recommended actions:
  • Add explicit acceptance criteria to the Jira ticket.
    Each AC should have a measurable pass/fail condition.
  • Ticket has zero acceptance criteria — add at least 3 before re-running.
```

---

## Skill layer

AutoQA learns from feedback. Run `autoqa feedback` after your test suite and pattern confidence scores update automatically. Patterns that consistently catch bugs get promoted. Degraded patterns get flagged for review.

```bash
autoqa skills health

  All skills healthy — no issues found.

autoqa skills version

  Active skill versions
  ──────────────────────────────────────
  package_allowlist              v1
  regulatory_tags_core           v1
  regulatory_tags_org            v1
  test_patterns                  v1
```

---

## Reference implementation

ABCD Bank Risk Technology is used throughout the docs and default config as a fictional banking reference. It demonstrates AutoQA configured for:

- Regulatory frameworks: SOX, PMLA, FIU-IND, Basel-III
- Domain edge cases: CTR thresholds, AML patterns, STR boundaries, Kinesis idempotency
- Stack: Python, AWS Lambda, RDS, Kinesis, Athena

Replace the ABCD Bank config with your own org in `autoqa setup`.

---

## Running the test suite

```bash
pytest tests/unit/ -v        # 642 tests, ~30 seconds
pytest tests/unit/ --tb=short
```

No external services required. All HTTP calls are mocked.

---

## Contributing

See [ARCHITECTURE.md](ARCHITECTURE.md) for design decisions, agent contracts, and the build order.

The invariants in Section 17 are the non-negotiables:
- Never pass raw dicts between agents — always use pydantic models from `core/contracts.py`
- Never hardcode API tokens
- Never generate tests for dead code paths
- The report is a Traceability report — never call it a SOX report in code or UI
- ABCD Bank is a fictional reference — never use real org names in code or docs

---

## Licence

MIT