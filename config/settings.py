"""
config/settings.py
==================
All configuration: env vars, thresholds, file paths.
Import this module wherever config is needed. Never hardcode values elsewhere.
"""

from __future__ import annotations

import os
from pathlib import Path

# ------------------------------------------------------------------
# Repo root
# ------------------------------------------------------------------
ROOT = Path(__file__).parent.parent

# ------------------------------------------------------------------
# API credentials (read from environment — never hardcode)
# ------------------------------------------------------------------
JIRA_BASE_URL: str = os.environ.get("JIRA_BASE_URL", "")
JIRA_PAT: str      = os.environ.get("JIRA_PAT", "")
GITHUB_PAT: str    = os.environ.get("GITHUB_PAT", "")

# ------------------------------------------------------------------
# Confidence gate thresholds
# ------------------------------------------------------------------
CONFIDENCE_THRESHOLD: float = 60.0         # below this → halt Phase 2

CONFIDENCE_WEIGHTS = {
    "ticket_quality":    0.35,
    "agent2_score":      0.30,
    "reconciliation":    0.35,
}

# ------------------------------------------------------------------
# Agent 2 risk score weights (sub-system 4)
# ------------------------------------------------------------------
RISK_SCORE_WEIGHTS = {
    "blast_radius":     0.30,
    "vuln_severity":    0.25,
    "complexity":       0.25,
    "change_frequency": 0.20,
}

# ------------------------------------------------------------------
# Code quality thresholds
# ------------------------------------------------------------------
CC_PRIORITY_THRESHOLD: int = 10         # cyclomatic complexity above this = priority flag
CVSS_CRITICAL_THRESHOLD: float = 9.0   # CVSS at/above this = halting flag
CVSS_HIGH_THRESHOLD: float = 7.0

# ------------------------------------------------------------------
# Config file paths
# ------------------------------------------------------------------
SKILLS_DIR          = ROOT / "config" / "skills"
SKILL_REGISTRY_PATH = ROOT / "config" / "skill_registry.yaml"
ORG_SETTINGS_PATH   = ROOT / "config" / "org_settings.yaml"
ALLOWLIST_PATH      = SKILLS_DIR / "package_allowlist_v1.yaml"
OSV_CACHE_PATH      = ROOT / "config" / "osv_cache.json"
SBOM_BASELINE_PATH  = ROOT / "config" / "sbom_baseline.json"

# ------------------------------------------------------------------
# Output paths
# ------------------------------------------------------------------
PYTEST_OUTPUT_DIR   = ROOT / "tests" / "autoqa"
REPORTS_DIR         = ROOT / "output" / "reports"
RUN_HISTORY_PATH    = ROOT / "output" / "run_history.json"

# ------------------------------------------------------------------
# Agent 1 scoring weights
# ------------------------------------------------------------------
TICKET_QUALITY_WEIGHTS = {
    "ac_completeness":       0.40,
    "ambiguity":             0.25,
    "linked_coverage":       0.20,
    "context_sufficiency":   0.15,
}

# ------------------------------------------------------------------
# Bandit codes that trigger halting flags
# ------------------------------------------------------------------
HALTING_BANDIT_CODES = {"B105", "B106", "B107"}  # hardcoded passwords/tokens
