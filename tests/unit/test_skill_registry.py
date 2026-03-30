"""
tests/unit/test_skill_registry.py
==================================
Unit tests for core/skill_registry.py.

All file operations use tmp_path — no real config files are read.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from core.skill_registry import SkillRegistry, get_registry


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_registry(tmp_path: Path, active_skills: dict) -> Path:
    """Write a minimal skill_registry.yaml to tmp_path."""
    path = tmp_path / "skill_registry.yaml"
    path.write_text(yaml.dump({"active_skills": active_skills}))
    return path


def _write_skill(skills_dir: Path, filename: str, content: dict) -> Path:
    skills_dir.mkdir(parents=True, exist_ok=True)
    path = skills_dir / filename
    path.write_text(yaml.dump(content))
    return path


def _make_registry(tmp_path: Path, active_skills: dict | None = None) -> SkillRegistry:
    """Create a SkillRegistry pointing to tmp_path files."""
    if active_skills is None:
        active_skills = {"test_patterns": {"version": "v1"}}
    reg_path   = _write_registry(tmp_path, active_skills)
    skills_dir = tmp_path / "skills"
    return SkillRegistry(registry_path=reg_path, skills_dir=skills_dir)


# ============================================================
# _load_registry
# ============================================================

class TestLoadRegistry:
    def test_returns_empty_dict_when_file_missing(self, tmp_path):
        reg = SkillRegistry(registry_path=tmp_path / "nope.yaml", skills_dir=tmp_path)
        result = reg._load_registry()
        assert result == {}

    def test_returns_parsed_dict_when_file_exists(self, tmp_path):
        reg_path = _write_registry(tmp_path, {"test_patterns": {"version": "v2"}})
        reg = SkillRegistry(registry_path=reg_path, skills_dir=tmp_path)
        result = reg._load_registry()
        assert result["active_skills"]["test_patterns"]["version"] == "v2"

    def test_returns_empty_dict_on_yaml_parse_error(self, tmp_path):
        bad_yaml = tmp_path / "bad.yaml"
        bad_yaml.write_text(": : : invalid yaml !!!")
        reg = SkillRegistry(registry_path=bad_yaml, skills_dir=tmp_path)
        # Should not raise
        result = reg._load_registry()
        assert isinstance(result, dict)

    def test_caches_result_on_second_call(self, tmp_path):
        reg_path = _write_registry(tmp_path, {})
        reg = SkillRegistry(registry_path=reg_path, skills_dir=tmp_path)

        # First call populates cache
        first = reg._load_registry()
        # Corrupt the file — second call should still return cached result
        reg_path.write_text(": bad")
        second = reg._load_registry()
        assert first is second   # same object → was cached


# ============================================================
# _active_version
# ============================================================

class TestActiveVersion:
    def test_returns_correct_version(self, tmp_path):
        reg = _make_registry(tmp_path, {"test_patterns": {"version": "v3"}})
        assert reg._active_version("test_patterns") == "v3"

    def test_returns_v1_default_when_skill_not_in_registry(self, tmp_path):
        reg = _make_registry(tmp_path, {})
        assert reg._active_version("missing_skill") == "v1"

    def test_returns_v1_default_when_registry_empty(self, tmp_path):
        reg = SkillRegistry(registry_path=tmp_path / "missing.yaml", skills_dir=tmp_path)
        assert reg._active_version("anything") == "v1"


# ============================================================
# _load_skill_file
# ============================================================

class TestLoadSkillFile:
    def test_builds_correct_path_from_template(self, tmp_path):
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir, "test_patterns_v1.yaml", {"patterns": [{"pattern_id": "p1"}]})
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"test_patterns": {"version": "v1"}}),
            skills_dir=skills_dir,
        )
        data = reg._load_skill_file("test_patterns", "test_patterns_{version}.yaml")
        assert "patterns" in data

    def test_returns_parsed_yaml_when_file_exists(self, tmp_path):
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir, "myskill_v1.yaml", {"key": "value"})
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"myskill": {"version": "v1"}}),
            skills_dir=skills_dir,
        )
        data = reg._load_skill_file("myskill", "myskill_{version}.yaml")
        assert data == {"key": "value"}

    def test_returns_empty_dict_when_file_missing(self, tmp_path):
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"myskill": {"version": "v1"}}),
            skills_dir=tmp_path / "skills",   # skills dir exists but has no files
        )
        (tmp_path / "skills").mkdir()
        data = reg._load_skill_file("myskill", "myskill_{version}.yaml")
        assert data == {}

    def test_returns_empty_dict_on_yaml_parse_error(self, tmp_path):
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        bad = skills_dir / "myskill_v1.yaml"
        bad.write_text(": : invalid yaml !!!")
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"myskill": {"version": "v1"}}),
            skills_dir=skills_dir,
        )
        data = reg._load_skill_file("myskill", "myskill_{version}.yaml")
        assert data == {}


# ============================================================
# load_test_patterns
# ============================================================

class TestLoadTestPatterns:
    def _skill_dir_with_patterns(self, tmp_path, patterns):
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir, "test_patterns_v1.yaml", {"patterns": patterns})
        return skills_dir

    def test_returns_patterns_list(self, tmp_path):
        patterns = [{"pattern_id": "p1", "confidence": {"score": 0.92}}]
        skills_dir = self._skill_dir_with_patterns(tmp_path, patterns)
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"test_patterns": {"version": "v1"}}),
            skills_dir=skills_dir,
        )
        result = reg.load_test_patterns()
        assert len(result) == 1
        assert result[0]["pattern_id"] == "p1"

    def test_filters_out_patterns_at_or_below_0_80(self, tmp_path):
        patterns = [
            {"pattern_id": "high",  "confidence": {"score": 0.92}},
            {"pattern_id": "exact", "confidence": {"score": 0.80}},  # excluded (<=)
            {"pattern_id": "low",   "confidence": {"score": 0.75}},
        ]
        skills_dir = self._skill_dir_with_patterns(tmp_path, patterns)
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"test_patterns": {"version": "v1"}}),
            skills_dir=skills_dir,
        )
        result = reg.load_test_patterns()
        assert len(result) == 1
        assert result[0]["pattern_id"] == "high"

    def test_returns_empty_list_when_file_missing(self, tmp_path):
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"test_patterns": {"version": "v1"}}),
            skills_dir=tmp_path / "skills",
        )
        (tmp_path / "skills").mkdir()
        assert reg.load_test_patterns() == []

    def test_returns_empty_list_when_patterns_key_absent(self, tmp_path):
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir, "test_patterns_v1.yaml", {"version": "1"})  # no "patterns"
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"test_patterns": {"version": "v1"}}),
            skills_dir=skills_dir,
        )
        assert reg.load_test_patterns() == []


# ============================================================
# load_regulatory_tags_core
# ============================================================

class TestLoadRegulatoryTagsCore:
    def test_returns_rules_list(self, tmp_path):
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir, "regulatory_tags_core_v1.yaml",
                     {"rules": [{"pattern": "*auth*", "tags": ["SOX"]}]})
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"regulatory_tags_core": {"version": "v1"}}),
            skills_dir=skills_dir,
        )
        result = reg.load_regulatory_tags_core()
        assert len(result) == 1
        assert result[0]["pattern"] == "*auth*"

    def test_returns_empty_list_when_file_missing(self, tmp_path):
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"regulatory_tags_core": {"version": "v1"}}),
            skills_dir=tmp_path / "skills",
        )
        (tmp_path / "skills").mkdir()
        assert reg.load_regulatory_tags_core() == []


# ============================================================
# load_regulatory_tags_org
# ============================================================

class TestLoadRegulatoryTagsOrg:
    def test_returns_rules_list(self, tmp_path):
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir, "regulatory_tags_org_v1.yaml",
                     {"rules": [{"pattern": "*payment*", "tags": ["CTR"]}]})
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"regulatory_tags_org": {"version": "v1"}}),
            skills_dir=skills_dir,
        )
        result = reg.load_regulatory_tags_org()
        assert len(result) == 1

    def test_returns_empty_list_when_file_missing(self, tmp_path):
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"regulatory_tags_org": {"version": "v1"}}),
            skills_dir=tmp_path / "skills",
        )
        (tmp_path / "skills").mkdir()
        assert reg.load_regulatory_tags_org() == []


# ============================================================
# load_regulatory_tags_all
# ============================================================

class TestLoadRegulatoryTagsAll:
    def test_merges_core_first_then_org(self, tmp_path):
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir, "regulatory_tags_core_v1.yaml",
                     {"rules": [{"pattern": "*core*", "tags": ["SOX"]}]})
        _write_skill(skills_dir, "regulatory_tags_org_v1.yaml",
                     {"rules": [{"pattern": "*org*", "tags": ["CTR"]}]})
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {
                "regulatory_tags_core": {"version": "v1"},
                "regulatory_tags_org":  {"version": "v1"},
            }),
            skills_dir=skills_dir,
        )
        result = reg.load_regulatory_tags_all()
        assert len(result) == 2
        assert result[0]["pattern"] == "*core*"
        assert result[1]["pattern"] == "*org*"

    def test_missing_core_returns_only_org(self, tmp_path):
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        _write_skill(skills_dir, "regulatory_tags_org_v1.yaml",
                     {"rules": [{"pattern": "*org*", "tags": ["CTR"]}]})
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {
                "regulatory_tags_core": {"version": "v1"},
                "regulatory_tags_org":  {"version": "v1"},
            }),
            skills_dir=skills_dir,
        )
        result = reg.load_regulatory_tags_all()
        assert len(result) == 1
        assert result[0]["pattern"] == "*org*"

    def test_missing_org_returns_only_core(self, tmp_path):
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        _write_skill(skills_dir, "regulatory_tags_core_v1.yaml",
                     {"rules": [{"pattern": "*core*", "tags": ["SOX"]}]})
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {
                "regulatory_tags_core": {"version": "v1"},
                "regulatory_tags_org":  {"version": "v1"},
            }),
            skills_dir=skills_dir,
        )
        result = reg.load_regulatory_tags_all()
        assert len(result) == 1
        assert result[0]["pattern"] == "*core*"

    def test_both_missing_returns_empty(self, tmp_path):
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {
                "regulatory_tags_core": {"version": "v1"},
                "regulatory_tags_org":  {"version": "v1"},
            }),
            skills_dir=skills_dir,
        )
        assert reg.load_regulatory_tags_all() == []


# ============================================================
# load_package_allowlist
# ============================================================

class TestLoadPackageAllowlist:
    def test_returns_full_skill_dict(self, tmp_path):
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir, "package_allowlist_v1.yaml",
                     {"approved": {"requests": {"version": "2.28.0"}}})
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"package_allowlist": {"version": "v1"}}),
            skills_dir=skills_dir,
        )
        result = reg.load_package_allowlist()
        assert "approved" in result
        assert "requests" in result["approved"]

    def test_returns_empty_dict_when_file_missing(self, tmp_path):
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        reg = SkillRegistry(
            registry_path=_write_registry(tmp_path, {"package_allowlist": {"version": "v1"}}),
            skills_dir=skills_dir,
        )
        assert reg.load_package_allowlist() == {}


# ============================================================
# active_skill_versions
# ============================================================

class TestActiveSkillVersions:
    def test_returns_all_skill_names_and_versions(self, tmp_path):
        reg = _make_registry(tmp_path, {
            "test_patterns":      {"version": "v2"},
            "regulatory_tags_core": {"version": "v1"},
        })
        versions = reg.active_skill_versions()
        assert versions == {
            "test_patterns":      "v2",
            "regulatory_tags_core": "v1",
        }

    def test_returns_empty_dict_when_registry_missing(self, tmp_path):
        reg = SkillRegistry(registry_path=tmp_path / "missing.yaml", skills_dir=tmp_path)
        assert reg.active_skill_versions() == {}


# ============================================================
# get_registry
# ============================================================

class TestGetRegistry:
    def test_returns_skill_registry_instance(self, tmp_path):
        result = get_registry(registry_path=tmp_path / "r.yaml", skills_dir=tmp_path)
        assert isinstance(result, SkillRegistry)

    def test_passes_registry_path_through(self, tmp_path):
        custom_path = tmp_path / "custom.yaml"
        reg = get_registry(registry_path=custom_path, skills_dir=tmp_path)
        assert reg._registry_path == custom_path

    def test_passes_skills_dir_through(self, tmp_path):
        custom_dir = tmp_path / "custom_skills"
        reg = get_registry(registry_path=tmp_path / "r.yaml", skills_dir=custom_dir)
        assert reg._skills_dir == custom_dir
