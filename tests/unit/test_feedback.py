"""
tests/unit/test_feedback.py
============================
Unit tests for autoqa/feedback.py

All file I/O uses tmp_path — no real config files are read.
"""

from __future__ import annotations

import json
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from autoqa.feedback import (
    _compute_trend,
    _resolve_skill_yaml,
    parse_junit_xml,
    update_pattern_confidence,
    update_run_history,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _xml(cases: list[str]) -> str:
    body = "\n".join(cases)
    return f'<?xml version="1.0"?>\n<testsuite name="pytest">\n{body}\n</testsuite>'


def _tc(name: str, classname: str = "", failure: str | None = None,
        error: str | None = None, sysout: str = "") -> str:
    """Build a <testcase> XML element string."""
    inner = ""
    if failure is not None:
        inner += f'<failure message="{failure}">{failure}</failure>'
    if error is not None:
        inner += f'<error message="{error}">{error}</error>'
    if sysout:
        inner += f"<system-out>{sysout}</system-out>"
    attrs = f'name="{name}" classname="{classname}"'
    if inner:
        return f"<testcase {attrs}>{inner}</testcase>"
    return f"<testcase {attrs}/>"


def _write_xml(path: Path, cases: list[str]) -> None:
    path.write_text(_xml(cases))


def _write_history(path: Path, runs: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(runs))


def _stat(pid: str, success: float = 1.0, error: float = 0.0,
          ts: str | None = None) -> dict:
    return {
        "pattern_id":   pid,
        "success_rate": success,
        "error_rate":   error,
        "timestamp":    ts or datetime.now(timezone.utc).isoformat(),
    }


def _run(run_id: str = "r1", pattern_stats: list[dict] | None = None) -> dict:
    return {
        "run_id":        run_id,
        "timestamp":     datetime.now(timezone.utc).isoformat(),
        "passed":        True,
        "score":         85.0,
        "pattern_stats": pattern_stats or [],
    }


def _make_patterns_yaml(path: Path, patterns: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": "1", "patterns": patterns}
    path.write_text(yaml.dump(data, default_flow_style=False, sort_keys=False))


def _pattern(pid: str, score: float = 0.92, trend: str = "stable") -> dict:
    return {
        "pattern_id": pid,
        "usage_count": 5,
        "confidence": {"score": score, "trend": trend, "sample_size": 0},
    }


# ============================================================
# parse_junit_xml
# ============================================================

class TestParseJunitXml:
    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            parse_junit_xml(tmp_path / "missing.xml")

    def test_invalid_xml_raises(self, tmp_path):
        bad = tmp_path / "bad.xml"
        bad.write_text("<not valid xml")
        with pytest.raises(ValueError):
            parse_junit_xml(bad)

    def test_passing_test_case(self, tmp_path):
        p = tmp_path / "results.xml"
        _write_xml(p, [_tc("test_foo")])
        results = parse_junit_xml(p)
        assert len(results) == 1
        assert results[0]["passed"] is True
        assert results[0]["error"] is False

    def test_failing_test_case(self, tmp_path):
        p = tmp_path / "results.xml"
        _write_xml(p, [_tc("test_foo", failure="assert 1 == 2")])
        results = parse_junit_xml(p)
        assert results[0]["passed"] is False
        assert results[0]["error"] is False
        assert "assert" in results[0]["message"]

    def test_error_test_case(self, tmp_path):
        p = tmp_path / "results.xml"
        _write_xml(p, [_tc("test_bar", error="RuntimeError")])
        results = parse_junit_xml(p)
        assert results[0]["passed"] is False
        assert results[0]["error"] is True

    def test_pattern_id_from_classname(self, tmp_path):
        p = tmp_path / "results.xml"
        _write_xml(p, [_tc("test_boundary", classname="Pattern.threshold_boundary_check")])
        results = parse_junit_xml(p)
        assert results[0]["pattern_id"] == "threshold_boundary_check"

    def test_pattern_id_from_name_marker(self, tmp_path):
        p = tmp_path / "results.xml"
        _write_xml(p, [_tc("test_x - Pattern: missing_field_check")])
        results = parse_junit_xml(p)
        assert results[0]["pattern_id"] == "missing_field_check"

    def test_pattern_id_from_sysout(self, tmp_path):
        p = tmp_path / "results.xml"
        _write_xml(p, [_tc("test_x", sysout="Pattern: dual_control_check")])
        results = parse_junit_xml(p)
        assert results[0]["pattern_id"] == "dual_control_check"

    def test_no_pattern_id_returns_none(self, tmp_path):
        p = tmp_path / "results.xml"
        _write_xml(p, [_tc("test_generic")])
        results = parse_junit_xml(p)
        assert results[0]["pattern_id"] is None

    def test_multiple_test_cases(self, tmp_path):
        p = tmp_path / "results.xml"
        _write_xml(p, [_tc("test_a"), _tc("test_b", failure="fail")])
        results = parse_junit_xml(p)
        assert len(results) == 2
        assert results[0]["passed"] is True
        assert results[1]["passed"] is False

    def test_testsuites_wrapper(self, tmp_path):
        p = tmp_path / "results.xml"
        p.write_text(textwrap.dedent("""\
            <?xml version="1.0"?>
            <testsuites>
              <testsuite name="s1">
                <testcase name="test_x" classname="Pattern.pid1"/>
              </testsuite>
            </testsuites>
        """))
        results = parse_junit_xml(p)
        assert len(results) == 1
        assert results[0]["pattern_id"] == "pid1"

    def test_test_name_includes_classname(self, tmp_path):
        p = tmp_path / "results.xml"
        _write_xml(p, [_tc("test_x", classname="MyClass")])
        results = parse_junit_xml(p)
        assert "MyClass" in results[0]["test_name"]


# ============================================================
# update_run_history
# ============================================================

class TestUpdateRunHistory:
    def _results(self, pid: str = "p1", passed: bool = True, error: bool = False):
        return [{"test_name": "t1", "pattern_id": pid,
                 "passed": passed, "error": error, "message": ""}]

    def test_creates_history_file(self, tmp_path):
        hist = tmp_path / "run_history.json"
        update_run_history("run-1", self._results(), hist)
        assert hist.exists()

    def test_updates_existing_run_entry(self, tmp_path):
        hist = tmp_path / "run_history.json"
        _write_history(hist, [_run("run-1")])
        update_run_history("run-1", self._results(), hist)
        data = json.loads(hist.read_text())
        entry = next(e for e in data if e["run_id"] == "run-1")
        assert entry["total_tests"] == 1

    def test_creates_stub_if_run_id_missing(self, tmp_path):
        hist = tmp_path / "run_history.json"
        update_run_history("new-run", self._results(), hist)
        data = json.loads(hist.read_text())
        assert any(e["run_id"] == "new-run" for e in data)

    def test_pass_rate_computed(self, tmp_path):
        hist = tmp_path / "run_history.json"
        results = [
            {"test_name": "t1", "pattern_id": "p1", "passed": True,  "error": False, "message": ""},
            {"test_name": "t2", "pattern_id": "p1", "passed": False, "error": False, "message": ""},
        ]
        update_run_history("r1", results, hist)
        data = json.loads(hist.read_text())
        entry = data[0]
        assert entry["pass_rate"] == pytest.approx(0.5)

    def test_error_count_tracked(self, tmp_path):
        hist = tmp_path / "run_history.json"
        results = [
            {"test_name": "t1", "pattern_id": "p1", "passed": False, "error": True, "message": ""},
        ]
        update_run_history("r1", results, hist)
        entry = json.loads(hist.read_text())[0]
        assert entry["error_count"] == 1

    def test_pattern_stats_written(self, tmp_path):
        hist = tmp_path / "run_history.json"
        update_run_history("r1", self._results("pid_x"), hist)
        entry = json.loads(hist.read_text())[0]
        pids = [s["pattern_id"] for s in entry["pattern_stats"]]
        assert "pid_x" in pids

    def test_tests_without_pattern_id_excluded_from_pattern_stats(self, tmp_path):
        hist = tmp_path / "run_history.json"
        results = [{"test_name": "t", "pattern_id": None,
                    "passed": True, "error": False, "message": ""}]
        update_run_history("r1", results, hist)
        entry = json.loads(hist.read_text())[0]
        assert entry["pattern_stats"] == []

    def test_patterns_used_list(self, tmp_path):
        hist = tmp_path / "run_history.json"
        results = [
            {"test_name": "t1", "pattern_id": "pa", "passed": True,  "error": False, "message": ""},
            {"test_name": "t2", "pattern_id": "pb", "passed": False, "error": False, "message": ""},
        ]
        update_run_history("r1", results, hist)
        entry = json.loads(hist.read_text())[0]
        assert set(entry["patterns_used"]) == {"pa", "pb"}

    def test_empty_results_zero_counts(self, tmp_path):
        hist = tmp_path / "run_history.json"
        update_run_history("r1", [], hist)
        entry = json.loads(hist.read_text())[0]
        assert entry["total_tests"] == 0
        assert entry["pass_rate"] == 0.0

    def test_existing_entries_preserved(self, tmp_path):
        hist = tmp_path / "run_history.json"
        _write_history(hist, [_run("old-run"), _run("r1")])
        update_run_history("r1", self._results(), hist)
        data = json.loads(hist.read_text())
        assert any(e["run_id"] == "old-run" for e in data)


# ============================================================
# update_pattern_confidence
# ============================================================

class TestUpdatePatternConfidence:
    def _setup(self, tmp_path, runs: list[dict],
               patterns: list[dict] | None = None) -> tuple[Path, Path]:
        hist = tmp_path / "run_history.json"
        _write_history(hist, runs)

        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        yaml_path = skills_dir / "test_patterns_v1.yaml"
        _make_patterns_yaml(yaml_path, patterns or [_pattern("pid1")])

        # Minimal registry pointing to v1
        reg = tmp_path / "skill_registry.yaml"
        reg.write_text(yaml.dump({
            "active_skills": {"test_patterns": {"version": "v1"}}
        }))
        return hist, skills_dir

    def test_updates_confidence_score(self, tmp_path):
        runs = [_run("r1", [_stat("pid1", success=0.8, error=0.0)])]
        hist, skills_dir = self._setup(tmp_path, runs)
        reg = tmp_path / "skill_registry.yaml"
        result = update_pattern_confidence(hist, skills_dir, reg)
        assert "pid1" in result
        assert result["pid1"] == pytest.approx(0.8, abs=0.01)

    def test_score_clamped_between_0_and_1(self, tmp_path):
        runs = [_run("r1", [_stat("pid1", success=1.0, error=0.0)])]
        hist, skills_dir = self._setup(tmp_path, runs)
        reg = tmp_path / "skill_registry.yaml"
        result = update_pattern_confidence(hist, skills_dir, reg)
        assert 0.0 <= result["pid1"] <= 1.0

    def test_error_rate_reduces_score(self, tmp_path):
        runs = [_run("r1", [_stat("pid1", success=1.0, error=0.5)])]
        hist, skills_dir = self._setup(tmp_path, runs)
        reg = tmp_path / "skill_registry.yaml"
        result = update_pattern_confidence(hist, skills_dir, reg)
        assert result["pid1"] == pytest.approx(0.5, abs=0.01)

    def test_yaml_updated_on_disk(self, tmp_path):
        runs = [_run("r1", [_stat("pid1", success=0.7)])]
        hist, skills_dir = self._setup(tmp_path, runs)
        reg = tmp_path / "skill_registry.yaml"
        update_pattern_confidence(hist, skills_dir, reg)
        data = yaml.safe_load((skills_dir / "test_patterns_v1.yaml").read_text())
        pat = next(p for p in data["patterns"] if p["pattern_id"] == "pid1")
        assert pat["confidence"]["score"] == pytest.approx(0.7, abs=0.01)

    def test_trend_improving(self, tmp_path):
        # 10 runs: first 5 at 0.3, last 5 at 0.9 → improving
        runs = (
            [_run(f"r{i}", [_stat("pid1", success=0.3)]) for i in range(5)] +
            [_run(f"r{i}", [_stat("pid1", success=0.9)]) for i in range(5, 10)]
        )
        hist, skills_dir = self._setup(tmp_path, runs)
        reg = tmp_path / "skill_registry.yaml"
        update_pattern_confidence(hist, skills_dir, reg)
        data = yaml.safe_load((skills_dir / "test_patterns_v1.yaml").read_text())
        pat = next(p for p in data["patterns"] if p["pattern_id"] == "pid1")
        assert pat["confidence"]["trend"] == "improving"

    def test_trend_degrading(self, tmp_path):
        runs = (
            [_run(f"r{i}", [_stat("pid1", success=0.9)]) for i in range(5)] +
            [_run(f"r{i}", [_stat("pid1", success=0.2)]) for i in range(5, 10)]
        )
        hist, skills_dir = self._setup(tmp_path, runs)
        reg = tmp_path / "skill_registry.yaml"
        update_pattern_confidence(hist, skills_dir, reg)
        data = yaml.safe_load((skills_dir / "test_patterns_v1.yaml").read_text())
        pat = next(p for p in data["patterns"] if p["pattern_id"] == "pid1")
        assert pat["confidence"]["trend"] == "degrading"

    def test_trend_stable_when_insufficient_data(self, tmp_path):
        runs = [_run("r1", [_stat("pid1", success=0.8)])]
        hist, skills_dir = self._setup(tmp_path, runs)
        reg = tmp_path / "skill_registry.yaml"
        update_pattern_confidence(hist, skills_dir, reg)
        data = yaml.safe_load((skills_dir / "test_patterns_v1.yaml").read_text())
        pat = next(p for p in data["patterns"] if p["pattern_id"] == "pid1")
        assert pat["confidence"]["trend"] == "stable"

    def test_sample_size_written(self, tmp_path):
        runs = [_run(f"r{i}", [_stat("pid1")]) for i in range(3)]
        hist, skills_dir = self._setup(tmp_path, runs)
        reg = tmp_path / "skill_registry.yaml"
        update_pattern_confidence(hist, skills_dir, reg)
        data = yaml.safe_load((skills_dir / "test_patterns_v1.yaml").read_text())
        pat = next(p for p in data["patterns"] if p["pattern_id"] == "pid1")
        assert pat["confidence"]["sample_size"] == 3

    def test_pattern_without_history_not_updated(self, tmp_path):
        runs = [_run("r1", [_stat("other_pid")])]
        hist, skills_dir = self._setup(tmp_path, runs)
        reg = tmp_path / "skill_registry.yaml"
        result = update_pattern_confidence(hist, skills_dir, reg)
        assert "pid1" not in result

    def test_missing_history_returns_empty(self, tmp_path):
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        _make_patterns_yaml(skills_dir / "test_patterns_v1.yaml", [_pattern("pid1")])
        reg = tmp_path / "skill_registry.yaml"
        reg.write_text(yaml.dump({"active_skills": {"test_patterns": {"version": "v1"}}}))
        result = update_pattern_confidence(tmp_path / "no_hist.json", skills_dir, reg)
        assert result == {}

    def test_missing_yaml_returns_empty(self, tmp_path):
        hist = tmp_path / "run_history.json"
        _write_history(hist, [_run("r1", [_stat("pid1")])])
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        reg = tmp_path / "skill_registry.yaml"
        reg.write_text(yaml.dump({"active_skills": {"test_patterns": {"version": "v99"}}}))
        result = update_pattern_confidence(hist, skills_dir, reg)
        assert result == {}

    def test_only_last_10_runs_used(self, tmp_path):
        # 15 runs: first 5 at 0.0, last 10 at 1.0 → score should be near 1.0
        runs = (
            [_run(f"r{i}", [_stat("pid1", success=0.0)]) for i in range(5)] +
            [_run(f"r{i}", [_stat("pid1", success=1.0)]) for i in range(5, 15)]
        )
        hist, skills_dir = self._setup(tmp_path, runs)
        reg = tmp_path / "skill_registry.yaml"
        result = update_pattern_confidence(hist, skills_dir, reg)
        assert result["pid1"] == pytest.approx(1.0, abs=0.01)


# ============================================================
# _compute_trend
# ============================================================

class TestComputeTrend:
    def test_stable_when_fewer_than_10_values(self):
        assert _compute_trend([0.5] * 9) == "stable"

    def test_stable_when_no_change(self):
        assert _compute_trend([0.8] * 10) == "stable"

    def test_improving(self):
        rates = [0.3] * 5 + [0.9] * 5
        assert _compute_trend(rates) == "improving"

    def test_degrading(self):
        rates = [0.9] * 5 + [0.2] * 5
        assert _compute_trend(rates) == "degrading"

    def test_small_change_is_stable(self):
        rates = [0.8] * 5 + [0.82] * 5
        assert _compute_trend(rates) == "stable"


# ============================================================
# _resolve_skill_yaml
# ============================================================

class TestResolveSkillYaml:
    def test_resolves_from_registry(self, tmp_path):
        skills = tmp_path / "skills"
        skills.mkdir()
        (skills / "test_patterns_v1.yaml").write_text("version: 1")
        reg = tmp_path / "skill_registry.yaml"
        reg.write_text(yaml.dump({"active_skills": {"test_patterns": {"version": "v1"}}}))
        path = _resolve_skill_yaml(skills, reg, "test_patterns")
        assert path is not None
        assert path.name == "test_patterns_v1.yaml"

    def test_falls_back_to_glob_when_registry_missing(self, tmp_path):
        skills = tmp_path / "skills"
        skills.mkdir()
        (skills / "test_patterns_v2.yaml").write_text("version: 2")
        path = _resolve_skill_yaml(skills, tmp_path / "no_reg.yaml", "test_patterns")
        assert path is not None
        assert "test_patterns_v2" in path.name

    def test_returns_none_when_no_yaml(self, tmp_path):
        skills = tmp_path / "skills"
        skills.mkdir()
        path = _resolve_skill_yaml(skills, tmp_path / "no_reg.yaml", "test_patterns")
        assert path is None
