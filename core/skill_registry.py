"""
core/skill_registry.py
======================
Single API for loading versioned skills.

All agents call this instead of reading YAML files directly.
This ensures every skill load goes through one path: the registry
file resolves the active version, then the skill file is loaded.

Usage:
    registry = SkillRegistry()
    patterns   = registry.load_test_patterns()
    core_rules = registry.load_regulatory_tags_core()
    org_rules  = registry.load_regulatory_tags_org()
    all_rules  = registry.load_regulatory_tags_all()
    allowlist  = registry.load_package_allowlist()
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from config.settings import SKILL_REGISTRY_PATH, SKILLS_DIR

log = logging.getLogger(__name__)

# Minimum confidence score to include a test pattern
_MIN_CONFIDENCE_SCORE = 0.80


class SkillRegistry:
    """Loads and caches active skill versions from config/skill_registry.yaml."""

    def __init__(
        self,
        registry_path: Path | None = None,
        skills_dir:    Path | None = None,
    ) -> None:
        """
        Args:
            registry_path: path to skill_registry.yaml.
                           Defaults to SKILL_REGISTRY_PATH from settings.
            skills_dir:    path to config/skills/ directory.
                           Defaults to SKILLS_DIR from settings.
        """
        self._registry_path = registry_path or SKILL_REGISTRY_PATH
        self._skills_dir    = skills_dir    or SKILLS_DIR
        self._registry_cache: dict | None = None

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _load_registry(self) -> dict:
        """Read skill_registry.yaml (cached after first load).

        Returns {} if file missing or unparseable — never raises.
        """
        if self._registry_cache is not None:
            return self._registry_cache

        if not self._registry_path.exists():
            log.warning("skill_registry.yaml not found at %s", self._registry_path)
            self._registry_cache = {}
            return self._registry_cache

        try:
            data = yaml.safe_load(self._registry_path.read_text()) or {}
            self._registry_cache = data
        except Exception as exc:
            log.warning("Could not parse skill_registry.yaml: %s", exc)
            self._registry_cache = {}

        return self._registry_cache

    def _active_version(self, skill_name: str) -> str:
        """Return the active version string for a skill, defaulting to 'v1'."""
        registry = self._load_registry()
        active   = registry.get("active_skills") or {}
        entry    = active.get(skill_name)
        if not entry:
            return "v1"
        return str(entry.get("version", "v1"))

    def _load_skill_file(self, skill_name: str, filename_template: str) -> dict:
        """Load a versioned skill YAML file.

        Args:
            skill_name:        registry key used to look up the active version.
            filename_template: e.g. "test_patterns_{version}.yaml"

        Returns:
            Parsed YAML dict, or {} on any error.
        """
        version  = self._active_version(skill_name)
        filename = filename_template.format(version=version)
        path     = self._skills_dir / filename

        if not path.exists():
            log.warning("Skill file not found: %s", path)
            return {}

        try:
            return yaml.safe_load(path.read_text()) or {}
        except Exception as exc:
            log.warning("Could not parse skill file %s: %s", path, exc)
            return {}

    # ------------------------------------------------------------------
    # Public loaders
    # ------------------------------------------------------------------

    def load_test_patterns(self) -> list[dict]:
        """Load test_patterns skill, filtered to confidence > 0.80.

        Returns list of pattern dicts (``skill["patterns"]`` or ``[]``).
        """
        data     = self._load_skill_file("test_patterns", "test_patterns_{version}.yaml")
        patterns = data.get("patterns") or []
        return [
            p for p in patterns
            if float((p.get("confidence") or {}).get("score", 0.0)) > _MIN_CONFIDENCE_SCORE
        ]

    def load_regulatory_tags_core(self) -> list[dict]:
        """Load regulatory_tags_core skill.

        Returns rules list or [].
        """
        data = self._load_skill_file(
            "regulatory_tags_core",
            "regulatory_tags_core_{version}.yaml",
        )
        return data.get("rules") or []

    def load_regulatory_tags_org(self) -> list[dict]:
        """Load regulatory_tags_org skill.

        Returns rules list or [].
        """
        data = self._load_skill_file(
            "regulatory_tags_org",
            "regulatory_tags_org_{version}.yaml",
        )
        return data.get("rules") or []

    def load_regulatory_tags_all(self) -> list[dict]:
        """Load and merge core + org rules (core first).

        Returns merged list; missing files contribute empty lists.
        """
        return self.load_regulatory_tags_core() + self.load_regulatory_tags_org()

    def load_package_allowlist(self) -> dict:
        """Load package_allowlist skill.

        Returns the full skill dict (callers use ``data.get("approved", {})``).
        """
        return self._load_skill_file(
            "package_allowlist",
            "package_allowlist_{version}.yaml",
        )

    def active_skill_versions(self) -> dict[str, str]:
        """Return dict of all skill names → active version string.

        Example: {"test_patterns": "v1", "regulatory_tags_core": "v1", ...}
        """
        registry = self._load_registry()
        active   = registry.get("active_skills") or {}
        return {
            name: str((entry or {}).get("version", "v1"))
            for name, entry in active.items()
        }


# ---------------------------------------------------------------------------
# Module-level convenience factory
# ---------------------------------------------------------------------------

def get_registry(
    registry_path: Path | None = None,
    skills_dir:    Path | None = None,
) -> SkillRegistry:
    """Return a SkillRegistry instance.

    Pass registry_path and skills_dir to inject test fixtures.
    In production, call with no args — uses settings defaults.
    """
    return SkillRegistry(registry_path=registry_path, skills_dir=skills_dir)
