"""
autoqa/skill_monitor.py
========================
Skill health monitor — checks skill files and run history for degraded patterns.

Called by: autoqa skills health
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from config.settings import RUN_HISTORY_PATH
from core.skill_registry import SkillRegistry, get_registry

log = logging.getLogger(__name__)

# Days without a run before a used pattern is considered STALE
_STALE_DAYS = 30

# Minimum success rate to avoid DEGRADED (over last 10 runs)
_DEGRADED_THRESHOLD = 0.40

# Maximum error rate before BROKEN
_BROKEN_ERROR_RATE = 0.20

# How many recent runs to consider for DEGRADED check
_DEGRADED_WINDOW = 10


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

class SkillHealthState(str, Enum):
    HEALTHY  = "healthy"
    DEGRADED = "degraded"
    STALE    = "stale"
    BROKEN   = "broken"


@dataclass
class SkillHealthAlert:
    skill_name:    str
    pattern_id:    str | None    # None for whole-skill alerts
    state:         SkillHealthState
    message:       str
    last_seen:     str | None    # ISO timestamp or None
    success_rate:  float | None  # None if no data


# ---------------------------------------------------------------------------
# Run-history parsing
# ---------------------------------------------------------------------------

def _load_run_history(history_path: Path) -> list[dict]:
    """Load run_history.json. Returns [] on any problem."""
    if not history_path.exists():
        return []
    try:
        data = json.loads(history_path.read_text())
    except Exception:
        return []
    if isinstance(data, list):
        return data
    # Support {"runs": [...]} wrapper
    if isinstance(data, dict):
        return data.get("runs") or []
    return []


def _parse_timestamp(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Per-pattern stats from run history
# ---------------------------------------------------------------------------

def _collect_pattern_stats(
    runs: list[dict],
) -> dict[str, list[dict]]:
    """Group pattern_stats entries by pattern_id across all runs.

    Returns {pattern_id: [stat_dict, ...]}.
    """
    by_pattern: dict[str, list[dict]] = {}
    for run in runs:
        for stat in run.get("pattern_stats") or []:
            pid = stat.get("pattern_id") or stat.get("rule_ref")
            if pid:
                by_pattern.setdefault(pid, []).append(stat)
    return by_pattern


# ---------------------------------------------------------------------------
# Health checks
# ---------------------------------------------------------------------------

def _check_degraded(
    pattern_id: str,
    skill_name: str,
    stats:      list[dict],
    alerts:     list[SkillHealthAlert],
) -> None:
    """Emit DEGRADED if avg success rate < 0.40 over last 10 runs."""
    recent = stats[-_DEGRADED_WINDOW:]
    if not recent:
        return
    success_rates = [
        float(s["success_rate"])
        for s in recent
        if "success_rate" in s
    ]
    if not success_rates:
        return
    avg = sum(success_rates) / len(success_rates)
    if avg < _DEGRADED_THRESHOLD:
        alerts.append(SkillHealthAlert(
            skill_name=skill_name,
            pattern_id=pattern_id,
            state=SkillHealthState.DEGRADED,
            message=f"avg success rate {avg:.2f} over last {len(recent)} run(s) (threshold {_DEGRADED_THRESHOLD})",
            last_seen=stats[-1].get("timestamp") if stats else None,
            success_rate=avg,
        ))


def _check_stale(
    pattern_id:     str,
    skill_name:     str,
    usage_count:    int,
    stats:          list[dict],
    alerts:         list[SkillHealthAlert],
) -> None:
    """Emit STALE if usage_count > 0 and last run > 30 days ago."""
    if usage_count == 0:
        return  # Never used — not expected to have runs yet
    if not stats:
        return  # No history data — can't determine staleness
    last_ts_str = stats[-1].get("timestamp")
    last_dt     = _parse_timestamp(last_ts_str)
    if last_dt is None:
        return
    age_days = (_now_utc() - last_dt).days
    if age_days > _STALE_DAYS:
        alerts.append(SkillHealthAlert(
            skill_name=skill_name,
            pattern_id=pattern_id,
            state=SkillHealthState.STALE,
            message=f"last used {age_days} days ago (threshold {_STALE_DAYS} days)",
            last_seen=last_ts_str,
            success_rate=None,
        ))


def _check_broken(
    pattern_id: str,
    skill_name: str,
    stats:      list[dict],
    alerts:     list[SkillHealthAlert],
) -> None:
    """Emit BROKEN if error_rate > 0.20 in any recorded run."""
    error_rates = [
        float(s["error_rate"])
        for s in stats
        if "error_rate" in s
    ]
    if not error_rates:
        return
    avg_error = sum(error_rates) / len(error_rates)
    if avg_error > _BROKEN_ERROR_RATE:
        alerts.append(SkillHealthAlert(
            skill_name=skill_name,
            pattern_id=pattern_id,
            state=SkillHealthState.BROKEN,
            message=f"error rate {avg_error:.2f} exceeds threshold {_BROKEN_ERROR_RATE}",
            last_seen=stats[-1].get("timestamp") if stats else None,
            success_rate=None,
        ))


# ---------------------------------------------------------------------------
# Main check function
# ---------------------------------------------------------------------------

def check_skill_health(
    registry:     SkillRegistry | None = None,
    history_path: Path | None = None,
) -> list[SkillHealthAlert]:
    """Scan run_history.json and skill files for health issues.

    Args:
        registry:     SkillRegistry instance (injectable for testing).
        history_path: path to run_history.json (injectable for testing).

    Returns:
        list of SkillHealthAlert. Empty list = all healthy.
    """
    reg  = registry     or get_registry()
    hist = history_path or RUN_HISTORY_PATH

    runs = _load_run_history(hist)
    if not runs:
        return []  # No data yet — assume healthy

    by_pattern = _collect_pattern_stats(runs)
    alerts:    list[SkillHealthAlert] = []

    # Inspect test_patterns skill
    patterns = reg.load_test_patterns()
    if not patterns and reg.active_skill_versions().get("test_patterns"):
        # Skill registered but returned nothing — file issue
        alerts.append(SkillHealthAlert(
            skill_name="test_patterns",
            pattern_id=None,
            state=SkillHealthState.BROKEN,
            message="test_patterns skill file is missing or unparseable",
            last_seen=None,
            success_rate=None,
        ))
    else:
        for pat in patterns:
            pid         = pat.get("pattern_id") or ""
            usage_count = int(pat.get("usage_count") or 0)
            stats       = by_pattern.get(pid) or []
            _check_degraded(pid, "test_patterns", stats, alerts)
            _check_stale(pid, "test_patterns", usage_count, stats, alerts)
            _check_broken(pid, "test_patterns", stats, alerts)

    # Inspect regulatory_tags skills
    for skill_name, loader in (
        ("regulatory_tags_core", reg.load_regulatory_tags_core),
        ("regulatory_tags_org",  reg.load_regulatory_tags_org),
    ):
        rules = loader()
        if not rules and reg.active_skill_versions().get(skill_name):
            alerts.append(SkillHealthAlert(
                skill_name=skill_name,
                pattern_id=None,
                state=SkillHealthState.BROKEN,
                message=f"{skill_name} skill file is missing or unparseable",
                last_seen=None,
                success_rate=None,
            ))
        else:
            for rule in rules:
                for ec in rule.get("edge_cases") or []:
                    rule_ref = ec.get("rule_ref") or ""
                    stats    = by_pattern.get(rule_ref) or []
                    _check_degraded(rule_ref, skill_name, stats, alerts)
                    _check_broken(rule_ref, skill_name, stats, alerts)

    return alerts


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

def format_health_report(alerts: list[SkillHealthAlert]) -> str:
    """Format alerts as a human-readable CLI table string."""
    if not alerts:
        return "  All skills healthy — no issues found."

    sep   = "  " + "\u2500" * 53
    lines = ["", "  Skill health report", sep]

    for a in alerts:
        pid_str   = (a.pattern_id or "")[:20]
        state_str = a.state.value.upper()
        lines.append(f"  {a.skill_name:<22} {pid_str:<20} {state_str}")
        if a.state == SkillHealthState.DEGRADED and a.success_rate is not None:
            lines.append(f"    success rate {a.success_rate:.2f} over last run(s)")
        elif a.state == SkillHealthState.STALE and a.last_seen:
            lines.append(f"    last used: {a.last_seen}")
        elif a.state == SkillHealthState.BROKEN:
            lines.append(f"    {a.message}")

    lines.append(sep)
    n = len(alerts)
    lines.append(f"  {n} issue(s) found. Run 'autoqa skills fix' to review.")
    lines.append("")
    return "\n".join(lines)
