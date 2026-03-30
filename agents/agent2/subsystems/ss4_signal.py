"""
agents/agent2/subsystems/ss4_signal.py
=======================================
Sub-system 4 — Component Signal Aggregator

Aggregates ss1 + ss2 + ss3 outputs into a ranked priority queue.
Run this LAST after ss1, ss2, ss3 are complete.

Risk score formula (all components in 0–1 range):
  risk_score = (blast_radius_rank * 0.30)
             + (vuln_severity_score * 0.25)
             + (complexity_score   * 0.25)
             + (change_frequency   * 0.20)

agent2_score (0–100, for confidence gate):
  vuln_penalty  = min(len(critical_cves) * 0.3, 1.0)
  agent2_score  = (mean(risk_scores) * 0.6 + (1 - vuln_penalty) * 0.4) * 100
"""

from __future__ import annotations

import fnmatch
import json
import logging
from pathlib import Path

from config.settings import RUN_HISTORY_PATH
from core.skill_registry import get_registry
from core.contracts import (
    CodeQuality,
    ComponentRiskEntry,
    ComponentSignal,
    DependencyGraph,
    RegulatoryTag,
    Severity,
    VulnerabilityReport,
)

log = logging.getLogger(__name__)

# Weights for risk score components
_W_BLAST    = 0.30
_W_VULN     = 0.25
_W_COMPLEX  = 0.25
_W_FREQ     = 0.20

# Vuln severity → score mapping
_VULN_SCORE = {
    Severity.CRITICAL: 1.0,
    Severity.HIGH:     0.7,
    Severity.MEDIUM:   0.4,
    Severity.LOW:      0.1,
    Severity.NONE:     0.0,
}

# CC denominator for normalization (CC/20 capped at 1.0)
_CC_DENOMINATOR = 20.0

# Default change_frequency when run_history is absent or module unseen
_DEFAULT_CHANGE_FREQ = 0.5

# change_frequency caps at 1.0 after this many appearances
_FREQ_SATURATION = 10


# ---------------------------------------------------------------------------
# Regulatory tag matching
# ---------------------------------------------------------------------------

class _TagRule:
    __slots__ = ("pattern", "tags")

    def __init__(self, pattern: str, tags: list[RegulatoryTag]) -> None:
        self.pattern = pattern.lower()
        self.tags = tags


def _load_regulatory_rules() -> list[_TagRule]:
    """Load and merge regulatory tag rules from all active skill files."""
    raw_rules = get_registry().load_regulatory_tags_all()
    rules: list[_TagRule] = []
    for rule in raw_rules:
        pattern  = rule.get("pattern", "")
        raw_tags: list[str] = rule.get("tags", [])
        tags: list[RegulatoryTag] = []
        for t in raw_tags:
            try:
                tags.append(RegulatoryTag(t))
            except ValueError:
                log.debug("Unknown regulatory tag: %s", t)
        rules.append(_TagRule(pattern, tags))
    return rules


def _match_tags(module_name: str, filepath: str, rules: list[_TagRule]) -> list[RegulatoryTag]:
    """Return deduplicated regulatory tags for a module by glob-matching rules."""
    # Match against both the dotted module name and the file path (lowercased)
    candidates = [module_name.lower(), filepath.lower().replace("\\", "/")]
    matched: list[RegulatoryTag] = []
    seen: set[RegulatoryTag] = set()

    for rule in rules:
        hit = any(fnmatch.fnmatch(c, rule.pattern) for c in candidates)
        if hit:
            for tag in rule.tags:
                if tag not in seen:
                    seen.add(tag)
                    matched.append(tag)
    return matched


# ---------------------------------------------------------------------------
# Run-history helpers
# ---------------------------------------------------------------------------

def _load_run_history() -> dict[str, int]:
    """Return {module_name: appearance_count} from run_history.json.

    Returns an empty dict if the file is missing or malformed.
    """
    if not RUN_HISTORY_PATH.exists():
        return {}
    try:
        data = json.loads(RUN_HISTORY_PATH.read_text())
        counts: dict[str, int] = {}
        for run in data.get("runs", []):
            for mod in run.get("changed_modules", []):
                counts[mod] = counts.get(mod, 0) + 1
        return counts
    except Exception as exc:
        log.warning("Could not read run_history.json: %s", exc)
        return {}


def _change_frequency(module_name: str, history_counts: dict[str, int]) -> float:
    """Compute change_frequency in [0, 1].  Default 0.5 when unseen."""
    count = history_counts.get(module_name, None)
    if count is None:
        return _DEFAULT_CHANGE_FREQ
    return min(count / _FREQ_SATURATION, 1.0)


# ---------------------------------------------------------------------------
# Per-module signal extraction
# ---------------------------------------------------------------------------

def _blast_radius_rank(module_name: str, dep_graph: DependencyGraph) -> float:
    """Return blast_radius_score / 100 (0–1) for the given module."""
    for entry in dep_graph.blast_radius_scores:
        if entry.module_name == module_name:
            return entry.blast_radius_score / 100.0
    return 0.0


def _module_vuln_severity_score(module_name: str, vuln_report: VulnerabilityReport) -> float:
    """Return the worst-case vuln severity score (0–1) for a specific module.

    Matches by checking whether the CVE's package name is a substring of the
    module name (e.g., package 'urllib3' matches module 'urllib3.handler').
    Falls back to 0.0 when no package name matches.
    """
    name_lower = module_name.lower()
    for finding in vuln_report.critical:
        if finding.package and finding.package.lower() in name_lower:
            return _VULN_SCORE[Severity.CRITICAL]
    for finding in vuln_report.high:
        if finding.package and finding.package.lower() in name_lower:
            return _VULN_SCORE[Severity.HIGH]
    for finding in vuln_report.medium:
        if finding.package and finding.package.lower() in name_lower:
            return _VULN_SCORE[Severity.MEDIUM]
    return 0.0


def _max_complexity_score(module_name: str, code_quality: CodeQuality) -> float:
    """Return max(CC) / 20 capped at 1.0 for the given module."""
    entries = [
        e for e in code_quality.complexity_scores if e.module_name == module_name
    ]
    if not entries:
        return 0.0
    max_cc = max(e.cyclomatic_complexity for e in entries)
    return min(max_cc / _CC_DENOMINATOR, 1.0)


# ---------------------------------------------------------------------------
# agent2_score
# ---------------------------------------------------------------------------

def _compute_agent2_score(
    risk_scores: list[float],
    vuln_report: VulnerabilityReport,
) -> float:
    """Compute the rolled-up agent2_score (0–100) for the confidence gate."""
    mean_risk = (sum(risk_scores) / len(risk_scores)) if risk_scores else 0.0
    vuln_penalty = min(len(vuln_report.critical) * 0.3, 1.0)
    raw = mean_risk * 0.6 + (1.0 - vuln_penalty) * 0.4
    return round(min(raw * 100.0, 100.0), 2)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def run(
    dep_graph: DependencyGraph,
    vuln_report: VulnerabilityReport,
    code_quality: CodeQuality,
    git_raw: dict,
) -> ComponentSignal:
    """Aggregate sub-system outputs into a ranked component risk signal.

    Args:
        dep_graph:    DependencyGraph from ss1
        vuln_report:  VulnerabilityReport from ss2
        code_quality: CodeQuality from ss3
        git_raw:      raw dict from GitFetcher (used for filepath lookup)

    Returns:
        ComponentSignal with priority_queue sorted by test_priority ascending.
    """
    # --- Load supporting data --------------------------------------------------
    rules         = _load_regulatory_rules()
    history_counts = _load_run_history()

    # Build filepath lookup from git_raw (module_name → filepath)
    python_files: list[str] = git_raw.get("python_files_changed", [])
    filepath_by_module: dict[str, str] = {}
    for fp in python_files:
        mn = _fp_to_module_name(fp)
        filepath_by_module[mn] = fp

    # --- Build one ComponentRiskEntry per changed module ----------------------
    entries: list[ComponentRiskEntry] = []

    for module_name in dep_graph.changed_modules:
        filepath = filepath_by_module.get(module_name, "")

        blast    = _blast_radius_rank(module_name, dep_graph)
        vuln     = _module_vuln_severity_score(module_name, vuln_report)
        complex_ = _max_complexity_score(module_name, code_quality)
        freq     = _change_frequency(module_name, history_counts)

        risk_score = (
            blast    * _W_BLAST
            + vuln   * _W_VULN
            + complex_ * _W_COMPLEX
            + freq   * _W_FREQ
        )

        tags = _match_tags(module_name, filepath, rules)

        entries.append(
            ComponentRiskEntry(
                module_name=module_name,
                risk_score=round(risk_score, 4),
                blast_radius_rank=blast,
                vuln_severity_score=vuln,
                complexity_score=complex_,
                change_frequency=freq,
                regulatory_tags=tags,
                test_priority=0,  # assigned after sorting
            )
        )

    # --- Sort by risk_score descending, assign priority -----------------------
    entries.sort(key=lambda e: e.risk_score, reverse=True)
    for rank, entry in enumerate(entries, start=1):
        # model_copy produces an updated copy (Pydantic v2)
        entries[rank - 1] = entry.model_copy(update={"test_priority": rank})

    # --- Regulatory tagged modules list ---------------------------------------
    regulatory_tagged_modules = [
        e.module_name for e in entries if e.regulatory_tags
    ]

    # --- agent2_score ---------------------------------------------------------
    risk_scores = [e.risk_score for e in entries]
    agent2_score = _compute_agent2_score(risk_scores, vuln_report)

    return ComponentSignal(
        priority_queue=entries,
        regulatory_tagged_modules=regulatory_tagged_modules,
        agent2_score=agent2_score,
    )


# ---------------------------------------------------------------------------
# Internal utility
# ---------------------------------------------------------------------------

def _fp_to_module_name(filepath: str) -> str:
    """Convert file path to dotted module name (mirrors ss1 logic)."""
    fp = filepath.replace("\\", "/")
    if fp.endswith("/__init__.py"):
        fp = fp[: -len("/__init__.py")]
    elif fp.endswith(".py"):
        fp = fp[:-3]
    return fp.replace("/", ".")
