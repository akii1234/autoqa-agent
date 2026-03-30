"""
tests/unit/test_skill_monitor.py
=================================
Unit tests for autoqa/skill_monitor.py

Uses tmp_path for all file operations — no real config files read.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from autoqa.skill_monitor import (
    SkillHealthAlert,
    SkillHealthState,
    check_skill_health,
    format_health_report,
)
from core.skill_registry import SkillRegistry


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _days_ago(n: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=n)


def _write_history(path: Path, runs: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"runs": runs}))


def _run_with_stats(pattern_id: str, success_rate: float = 1.0,
                    error_rate: float = 0.0,
                    timestamp: str | None = None) -> dict:
    return {
        "pattern_stats": [{
            "pattern_id":   pattern_id,
            "success_rate": success_rate,
            "error_rate":   error_rate,
            "timestamp":    timestamp or _iso(_days_ago(1)),
        }]
    }


def _make_registry(patterns: list[dict] | None = None,
                   core_rules: list[dict] | None = None,
                   org_rules: list[dict] | None = None,
                   versions: dict | None = None) -> MagicMock:
    """Create a mock SkillRegistry with configurable return values."""
    reg = MagicMock(spec=SkillRegistry)
    reg.load_test_patterns.return_value      = patterns or []
    reg.load_regulatory_tags_core.return_value = core_rules or []
    reg.load_regulatory_tags_org.return_value  = org_rules  or []
    reg.active_skill_versions.return_value   = versions or {}
    return reg


def _pattern(pattern_id: str, usage_count: int = 1, confidence: float = 0.92) -> dict:
    return {
        "pattern_id":  pattern_id,
        "usage_count": usage_count,
        "confidence":  {"score": confidence},
    }


def _rule(rule_ref: str) -> dict:
    return {
        "pattern": "*x*",
        "tags": [],
        "edge_cases": [
            {"rule_ref": rule_ref, "description": "test", "inputs": {}, "expected": "ok"},
        ],
    }


# ============================================================
# check_skill_health — basic cases
# ============================================================

class TestCheckSkillHealthBasic:
    def test_returns_empty_when_history_missing(self, tmp_path):
        reg = _make_registry()
        result = check_skill_health(registry=reg, history_path=tmp_path / "no_history.json")
        assert result == []

    def test_returns_empty_when_history_is_empty_list(self, tmp_path):
        hist = tmp_path / "run_history.json"
        hist.write_text("[]")
        reg = _make_registry()
        result = check_skill_health(registry=reg, history_path=hist)
        assert result == []

    def test_returns_empty_when_all_healthy(self, tmp_path):
        hist = tmp_path / "run_history.json"
        _write_history(hist, [_run_with_stats("threshold_boundary", success_rate=0.95)])
        reg = _make_registry(patterns=[_pattern("threshold_boundary")])
        result = check_skill_health(registry=reg, history_path=hist)
        assert result == []


# ============================================================
# DEGRADED detection
# ============================================================

class TestDegraded:
    def test_pattern_with_low_avg_success_is_degraded(self, tmp_path):
        hist = tmp_path / "run_history.json"
        runs = [_run_with_stats("bad_pattern", success_rate=0.30) for _ in range(5)]
        _write_history(hist, runs)
        reg = _make_registry(patterns=[_pattern("bad_pattern")])
        alerts = check_skill_health(registry=reg, history_path=hist)
        states = {a.state for a in alerts}
        assert SkillHealthState.DEGRADED in states

    def test_pattern_with_good_avg_success_not_degraded(self, tmp_path):
        hist = tmp_path / "run_history.json"
        runs = [_run_with_stats("good_pattern", success_rate=0.85) for _ in range(5)]
        _write_history(hist, runs)
        reg = _make_registry(patterns=[_pattern("good_pattern")])
        alerts = check_skill_health(registry=reg, history_path=hist)
        assert not any(a.state == SkillHealthState.DEGRADED for a in alerts)

    def test_only_last_10_runs_count_for_degraded(self, tmp_path):
        """14 runs: first 4 very high, last 10 very low → should be DEGRADED."""
        hist = tmp_path / "run_history.json"
        old_runs = [_run_with_stats("pid", success_rate=0.99) for _ in range(4)]
        new_runs = [_run_with_stats("pid", success_rate=0.10) for _ in range(10)]
        _write_history(hist, old_runs + new_runs)
        reg = _make_registry(patterns=[_pattern("pid")])
        alerts = check_skill_health(registry=reg, history_path=hist)
        assert any(a.state == SkillHealthState.DEGRADED and a.pattern_id == "pid"
                   for a in alerts)


# ============================================================
# STALE detection
# ============================================================

class TestStale:
    def test_pattern_not_used_recently_is_stale(self, tmp_path):
        hist = tmp_path / "run_history.json"
        old_ts = _iso(_days_ago(45))
        _write_history(hist, [_run_with_stats("old_pattern", timestamp=old_ts)])
        reg = _make_registry(patterns=[_pattern("old_pattern", usage_count=5)])
        alerts = check_skill_health(registry=reg, history_path=hist)
        assert any(a.state == SkillHealthState.STALE and a.pattern_id == "old_pattern"
                   for a in alerts)

    def test_never_used_pattern_not_stale(self, tmp_path):
        """usage_count=0 means never used — not expected → no STALE."""
        hist = tmp_path / "run_history.json"
        old_ts = _iso(_days_ago(45))
        _write_history(hist, [_run_with_stats("never_used", timestamp=old_ts)])
        reg = _make_registry(patterns=[_pattern("never_used", usage_count=0)])
        alerts = check_skill_health(registry=reg, history_path=hist)
        assert not any(a.state == SkillHealthState.STALE and a.pattern_id == "never_used"
                       for a in alerts)

    def test_recently_used_pattern_not_stale(self, tmp_path):
        hist = tmp_path / "run_history.json"
        recent_ts = _iso(_days_ago(5))
        _write_history(hist, [_run_with_stats("recent", timestamp=recent_ts)])
        reg = _make_registry(patterns=[_pattern("recent", usage_count=3)])
        alerts = check_skill_health(registry=reg, history_path=hist)
        assert not any(a.state == SkillHealthState.STALE and a.pattern_id == "recent"
                       for a in alerts)


# ============================================================
# BROKEN detection
# ============================================================

class TestBroken:
    def test_pattern_with_high_error_rate_is_broken(self, tmp_path):
        hist = tmp_path / "run_history.json"
        _write_history(hist, [_run_with_stats("erring", error_rate=0.50)])
        reg = _make_registry(patterns=[_pattern("erring")])
        alerts = check_skill_health(registry=reg, history_path=hist)
        assert any(a.state == SkillHealthState.BROKEN and a.pattern_id == "erring"
                   for a in alerts)

    def test_pattern_with_low_error_rate_not_broken(self, tmp_path):
        hist = tmp_path / "run_history.json"
        _write_history(hist, [_run_with_stats("good", error_rate=0.05)])
        reg = _make_registry(patterns=[_pattern("good")])
        alerts = check_skill_health(registry=reg, history_path=hist)
        assert not any(a.state == SkillHealthState.BROKEN and a.pattern_id == "good"
                       for a in alerts)


# ============================================================
# Missing skill file → whole-skill BROKEN alert
# ============================================================

class TestMissingSkillFile:
    def test_missing_test_patterns_file_adds_broken_alert(self, tmp_path):
        hist = tmp_path / "run_history.json"
        # At least one run so health check runs
        _write_history(hist, [{"pattern_stats": []}])
        # Registry says test_patterns is active but load_test_patterns returns []
        reg = _make_registry(
            patterns=[],
            versions={"test_patterns": "v1"},
        )
        alerts = check_skill_health(registry=reg, history_path=hist)
        assert any(a.skill_name == "test_patterns" and a.pattern_id is None
                   and a.state == SkillHealthState.BROKEN for a in alerts)

    def test_broken_alert_message_mentions_skill_name(self, tmp_path):
        hist = tmp_path / "run_history.json"
        _write_history(hist, [{"pattern_stats": []}])
        reg = _make_registry(patterns=[], versions={"test_patterns": "v1"})
        alerts = check_skill_health(registry=reg, history_path=hist)
        broken = [a for a in alerts if a.pattern_id is None and a.skill_name == "test_patterns"]
        assert len(broken) == 1
        assert "test_patterns" in broken[0].message


# ============================================================
# format_health_report
# ============================================================

class TestFormatHealthReport:
    def test_empty_alerts_returns_all_healthy(self):
        result = format_health_report([])
        assert "All skills healthy" in result

    def test_degraded_alert_in_output(self):
        alerts = [SkillHealthAlert(
            skill_name="test_patterns",
            pattern_id="threshold_check",
            state=SkillHealthState.DEGRADED,
            message="low success",
            last_seen=None,
            success_rate=0.25,
        )]
        result = format_health_report(alerts)
        assert "test_patterns" in result
        assert "DEGRADED" in result

    def test_multiple_alerts_all_appear(self):
        alerts = [
            SkillHealthAlert("test_patterns", "p1", SkillHealthState.DEGRADED,
                             "msg", None, 0.3),
            SkillHealthAlert("regulatory_tags_core", "r1", SkillHealthState.STALE,
                             "msg", _iso(_days_ago(45)), None),
        ]
        result = format_health_report(alerts)
        assert "test_patterns" in result
        assert "regulatory_tags_core" in result

    def test_success_rate_in_degraded_message(self):
        alerts = [SkillHealthAlert(
            skill_name="test_patterns", pattern_id="p1",
            state=SkillHealthState.DEGRADED, message="",
            last_seen=None, success_rate=0.25,
        )]
        result = format_health_report(alerts)
        assert "0.25" in result

    def test_last_seen_in_stale_message(self):
        ts = _iso(_days_ago(40))
        alerts = [SkillHealthAlert(
            skill_name="test_patterns", pattern_id="p1",
            state=SkillHealthState.STALE, message="",
            last_seen=ts, success_rate=None,
        )]
        result = format_health_report(alerts)
        assert ts in result

    def test_footer_shows_correct_count(self):
        alerts = [
            SkillHealthAlert("sp", "p1", SkillHealthState.DEGRADED, "", None, 0.1),
            SkillHealthAlert("sp", "p2", SkillHealthState.BROKEN, "", None, None),
        ]
        result = format_health_report(alerts)
        assert "2 issue(s)" in result
