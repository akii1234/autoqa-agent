---
name: confidence-gate
description: >
  Evaluates Phase 1 outputs and decides whether Phase 2 should run.
  Call this after Agent 1, Agent 2, and Agent 3 have all completed.
  Returns (passed, breakdown, halt_report). If passed=False, Phase 2 must not run.
tools: Read
model: sonnet
---

# Confidence Gate

## What I do
Compute a composite confidence score and make the proceed/halt decision.
Implemented in `core/confidence_gate.py` — call `evaluate(ticket, agent2, agent3)`.

## Formula
```
confidence_score =
  (ticket.ticket_quality_score * 0.35)
  + (agent2.agent2_score       * 0.30)
  + (agent3.reconciliation_score * 0.35)

PASS condition: score >= 60 AND agent2.halting_flags == []
HALT condition: score < 60 OR agent2.halting_flags != []
```

## Halt report contents (when halting)
- `halt_reasons` — HaltReason enums (from agent2.halting_flags + LOW_CONFIDENCE if score < 60)
- `ticket_gaps` — from agent1.gaps
- `code_issues` — human-readable CVE and secret descriptions
- `reconciliation_gaps` — high-severity gaps from agent3
- `recommended_actions` — specific fix instructions per issue

## Hard rule
If `agent2.halting_flags` is non-empty → HALT regardless of composite score.
A perfect ticket score cannot override a critical CVE or hardcoded secret.

## Output
Return `(bool, ConfidenceScoreBreakdown, HaltReport | None)` tuple.
If passed → third element is None.
If halted → third element is fully populated HaltReport.
