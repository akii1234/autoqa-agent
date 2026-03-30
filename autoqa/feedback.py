"""
autoqa/feedback.py
==================
Feedback loop — parses pytest JUnit XML results and updates run_history.json
and pattern confidence scores in the test_patterns skill YAML.

Called by: autoqa feedback --junit <path>
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

import yaml

from config.settings import RUN_HISTORY_PATH, ROOT

log = logging.getLogger(__name__)

# How many recent runs to use for confidence scoring
_CONFIDENCE_WINDOW = 10

# Trend detection: compare avg of last 5 vs avg of prior 5
_TREND_WINDOW = 5

# Minimum score change to declare a trend
_TREND_THRESHOLD = 0.05

# Default skills directory and registry path
_SKILLS_DIR      = ROOT / "config" / "skills"
_REGISTRY_PATH   = ROOT / "config" / "skill_registry.yaml"


# ---------------------------------------------------------------------------
# parse_junit_xml
# ---------------------------------------------------------------------------

def parse_junit_xml(xml_path: Path) -> list[dict]:
    """
    Parse a JUnit XML file produced by pytest --junit-xml.

    For each test case, attempt to extract a pattern_id from either:
      - The ``classname`` attribute (e.g. ``Pattern.threshold_boundary_check``)
      - A ``"Pattern: <id>"`` marker in the test body / system-out text

    Returns a list of dicts::

        {
            "test_name":  str,
            "pattern_id": str | None,
            "passed":     bool,
            "error":      bool,
            "message":    str,   # failure/error message or ""
        }
    """
    if not xml_path.exists():
        raise FileNotFoundError(f"JUnit XML not found: {xml_path}")

    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid JUnit XML: {exc}") from exc

    root = tree.getroot()

    # Support both <testsuites><testsuite>... and <testsuite>... at root
    if root.tag == "testsuites":
        suites = list(root)
    elif root.tag == "testsuite":
        suites = [root]
    else:
        suites = list(root.iter("testsuite"))

    results: list[dict] = []

    for suite in suites:
        for tc in suite.iter("testcase"):
            name      = tc.get("name", "")
            classname = tc.get("classname", "")

            pattern_id = _extract_pattern_id(name, classname, tc)

            failure = tc.find("failure")
            error   = tc.find("error")

            passed    = (failure is None and error is None)
            is_error  = error is not None
            message   = ""
            if failure is not None:
                message = failure.get("message", "") or (failure.text or "")
            elif error is not None:
                message = error.get("message", "") or (error.text or "")

            results.append({
                "test_name":  f"{classname}::{name}" if classname else name,
                "pattern_id": pattern_id,
                "passed":     passed,
                "error":      is_error,
                "message":    message.strip(),
            })

    return results


def _extract_pattern_id(name: str, classname: str, tc: ET.Element) -> str | None:
    """Try several heuristics to extract a pattern_id from a test case element."""
    # 1. Classname like "Pattern.threshold_boundary_check"
    m = re.match(r"^Pattern\.(\w+)$", classname)
    if m:
        return m.group(1)

    # 2. "Pattern: <id>" anywhere in name or classname
    for text in (name, classname):
        m2 = re.search(r"Pattern:\s*(\w+)", text, re.IGNORECASE)
        if m2:
            return m2.group(1)

    # 3. system-out or body text
    for child in tc:
        text = child.text or ""
        m3 = re.search(r"Pattern:\s*(\w+)", text, re.IGNORECASE)
        if m3:
            return m3.group(1)

    # 4. test name directly contains a snake_case pattern id hint
    m4 = re.search(r"pattern_id[=:]\s*(\w+)", name, re.IGNORECASE)
    if m4:
        return m4.group(1)

    return None


# ---------------------------------------------------------------------------
# update_run_history
# ---------------------------------------------------------------------------

def update_run_history(
    run_id:       str,
    test_results: list[dict],
    history_path: Path | None = None,
) -> None:
    """
    Find the run entry for *run_id* in run_history.json and enrich it with
    pattern-level stats derived from *test_results*.

    Adds/updates these keys on the matching entry::

        patterns_used:  list[str]   — unique pattern_ids found (excluding None)
        total_tests:    int
        passed_count:   int
        error_count:    int
        pass_rate:      float       — passed_count / total_tests (0 if 0 tests)
        pattern_stats:  list[dict]  — per-pattern aggregated stats

    Each ``pattern_stats`` entry::

        {
            "pattern_id":   str,
            "success_rate": float,
            "error_rate":   float,
            "timestamp":    str,    # ISO-8601 UTC
        }

    If no entry for *run_id* exists a new stub is appended so the stats are
    not lost.
    """
    hist = history_path or RUN_HISTORY_PATH
    hist.parent.mkdir(parents=True, exist_ok=True)

    history: list[dict] = []
    if hist.exists():
        try:
            history = json.loads(hist.read_text())
        except (json.JSONDecodeError, ValueError):
            history = []

    # Aggregate per-pattern stats from test_results
    per_pattern: dict[str, dict[str, Any]] = {}
    for tr in test_results:
        pid = tr.get("pattern_id")
        if not pid:
            continue
        if pid not in per_pattern:
            per_pattern[pid] = {"total": 0, "passed": 0, "errors": 0}
        per_pattern[pid]["total"]  += 1
        per_pattern[pid]["passed"] += 1 if tr.get("passed") else 0
        per_pattern[pid]["errors"] += 1 if tr.get("error") else 0

    ts  = datetime.now(timezone.utc).isoformat()
    pattern_stats = [
        {
            "pattern_id":   pid,
            "success_rate": v["passed"] / v["total"] if v["total"] else 0.0,
            "error_rate":   v["errors"] / v["total"] if v["total"] else 0.0,
            "timestamp":    ts,
        }
        for pid, v in per_pattern.items()
    ]

    total        = len(test_results)
    passed_count = sum(1 for t in test_results if t.get("passed"))
    error_count  = sum(1 for t in test_results if t.get("error"))
    pass_rate    = passed_count / total if total else 0.0

    # Find existing entry or create a stub
    entry = next((e for e in history if e.get("run_id") == run_id), None)
    if entry is None:
        entry = {"run_id": run_id, "timestamp": ts}
        history.append(entry)

    entry.update({
        "patterns_used": list(per_pattern.keys()),
        "total_tests":   total,
        "passed_count":  passed_count,
        "error_count":   error_count,
        "pass_rate":     pass_rate,
        "pattern_stats": pattern_stats,
    })

    hist.write_text(json.dumps(history, indent=2))


# ---------------------------------------------------------------------------
# update_pattern_confidence
# ---------------------------------------------------------------------------

def update_pattern_confidence(
    history_path:  Path | None = None,
    skills_dir:    Path | None = None,
    registry_path: Path | None = None,
) -> dict[str, float]:
    """
    Re-compute confidence scores for all patterns in test_patterns_v*.yaml
    based on the last *_CONFIDENCE_WINDOW* runs in run_history.json.

    Algorithm per pattern:
    1. Collect all ``pattern_stats`` entries for this pattern_id from the
       last 10 runs (most recent first).
    2. new_score = avg(success_rate) * (1 - avg(error_rate))
    3. trend: compare avg of last 5 vs avg of prior 5 runs' success_rates.
       If diff > +0.05 → "improving", < -0.05 → "degrading", else "stable".
    4. Write updated score, trend, sample_size, last_updated back into the
       YAML file (in-place, preserving all other content).

    Returns a dict of {pattern_id: new_score} for all updated patterns.
    """
    hist_path  = history_path  or RUN_HISTORY_PATH
    s_dir      = skills_dir    or _SKILLS_DIR
    reg_path   = registry_path or _REGISTRY_PATH

    # Load run history
    history: list[dict] = []
    if hist_path.exists():
        try:
            history = json.loads(hist_path.read_text())
        except (json.JSONDecodeError, ValueError):
            history = []

    # Find the active test_patterns skill file
    yaml_path = _resolve_skill_yaml(s_dir, reg_path, "test_patterns")
    if yaml_path is None or not yaml_path.exists():
        log.warning("test_patterns skill YAML not found — skipping confidence update")
        return {}

    skill_data = yaml.safe_load(yaml_path.read_text()) or {}
    patterns   = skill_data.get("patterns") or []
    if not patterns:
        return {}

    # Collect per-pattern stats from the last _CONFIDENCE_WINDOW runs
    per_pattern = _collect_pattern_stats_from_history(history)

    updated: dict[str, float] = {}
    today   = datetime.now(timezone.utc).date().isoformat()

    for pat in patterns:
        pid  = pat.get("pattern_id") or ""
        if not pid:
            continue

        stats = per_pattern.get(pid) or []  # list of stat dicts, chronological
        if not stats:
            continue

        recent = stats[-_CONFIDENCE_WINDOW:]

        success_rates = [float(s["success_rate"]) for s in recent if "success_rate" in s]
        error_rates   = [float(s["error_rate"])   for s in recent if "error_rate"   in s]

        if not success_rates:
            continue

        avg_success = sum(success_rates) / len(success_rates)
        avg_error   = sum(error_rates)   / len(error_rates) if error_rates else 0.0
        new_score   = avg_success * (1.0 - avg_error)
        new_score   = max(0.0, min(1.0, round(new_score, 4)))

        trend = _compute_trend(success_rates)

        # Update in-place
        if "confidence" not in pat or not isinstance(pat["confidence"], dict):
            pat["confidence"] = {}
        pat["confidence"]["score"]        = new_score
        pat["confidence"]["trend"]        = trend
        pat["confidence"]["sample_size"]  = len(recent)
        pat["confidence"]["last_updated"] = today

        updated[pid] = new_score

    # Write back
    yaml_path.write_text(yaml.dump(skill_data, default_flow_style=False, sort_keys=False))
    return updated


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _collect_pattern_stats_from_history(history: list[dict]) -> dict[str, list[dict]]:
    """Group pattern_stats entries by pattern_id across all runs (chronological)."""
    by_pattern: dict[str, list[dict]] = {}
    for run in history:
        for stat in run.get("pattern_stats") or []:
            pid = stat.get("pattern_id")
            if pid:
                by_pattern.setdefault(pid, []).append(stat)
    return by_pattern


def _compute_trend(success_rates: list[float]) -> str:
    """
    Compare the avg of the most recent _TREND_WINDOW rates vs the prior
    _TREND_WINDOW rates.  Needs at least 2 * _TREND_WINDOW entries to
    produce a non-stable result.
    """
    if len(success_rates) < 2 * _TREND_WINDOW:
        return "stable"
    prior  = success_rates[-2 * _TREND_WINDOW:-_TREND_WINDOW]
    recent = success_rates[-_TREND_WINDOW:]
    diff   = (sum(recent) / len(recent)) - (sum(prior) / len(prior))
    if diff > _TREND_THRESHOLD:
        return "improving"
    if diff < -_TREND_THRESHOLD:
        return "degrading"
    return "stable"


def _resolve_skill_yaml(skills_dir: Path, registry_path: Path, skill_name: str) -> Path | None:
    """Look up the active version for *skill_name* in registry and return its YAML path."""
    if not registry_path.exists():
        # Fallback: find the latest vN file by glob
        candidates = sorted(skills_dir.glob(f"{skill_name}_v*.yaml"))
        return candidates[-1] if candidates else None

    try:
        reg = yaml.safe_load(registry_path.read_text()) or {}
    except Exception:
        reg = {}

    # Registry may have format: {skills: {test_patterns: {active_version: "v1"}}}
    skills_block = reg.get("skills") or {}
    skill_block  = skills_block.get(skill_name) or {}
    version      = skill_block.get("active_version") or skill_block.get("version")

    if version:
        # Normalise "v1" → "v1", "1" → "v1"
        v = version if version.startswith("v") else f"v{version}"
        candidate = skills_dir / f"{skill_name}_{v}.yaml"
        if candidate.exists():
            return candidate

    # Fallback glob
    candidates = sorted(skills_dir.glob(f"{skill_name}_v*.yaml"))
    return candidates[-1] if candidates else None
