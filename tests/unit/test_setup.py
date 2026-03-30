"""
tests/unit/test_setup.py
=========================
Unit tests for autoqa/setup.py — interactive setup wizard.

All tests use tmp_path for file I/O and skip_connection_check=True.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from autoqa.setup import (
    _ensure_gitignore,
    _write_env,
    _write_org_settings,
    run_setup_wizard,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _invoke(inputs: list[str], tmp_path: Path) -> dict:
    """Run the wizard with simulated user inputs, isolated to tmp_path."""
    settings_path = tmp_path / "org_settings.yaml"
    env_path      = tmp_path / ".env"
    raw_input     = "\n".join(inputs) + "\n"

    # Patch stdin via click's CliRunner
    from click.testing import CliRunner
    runner = CliRunner()

    result_cfg: dict = {}

    def _run():
        nonlocal result_cfg
        result_cfg = run_setup_wizard(
            org_settings_path=settings_path,
            env_path=env_path,
            skip_connection_check=True,
        )

    with runner.isolated_filesystem():
        # We need to feed prompts — use click's echo_input mechanism
        import io
        import sys
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(raw_input)
        try:
            _run()
        finally:
            sys.stdin = old_stdin

    return result_cfg


def _wizard(inputs: list[str], tmp_path: Path) -> tuple[dict, Path, Path]:
    """
    Run the wizard by directly calling run_setup_wizard with a monkeypatched stdin.
    Returns (cfg, settings_path, env_path).
    """
    settings_path = tmp_path / "org_settings.yaml"
    env_path      = tmp_path / ".env"
    raw_input     = "\n".join(inputs) + "\n"

    import io
    import sys

    old_stdin = sys.stdin
    sys.stdin = io.StringIO(raw_input)
    try:
        cfg = run_setup_wizard(
            org_settings_path=settings_path,
            env_path=env_path,
            skip_connection_check=True,
        )
    finally:
        sys.stdin = old_stdin

    return cfg, settings_path, env_path


# Minimal input sequences (all defaults accepted)
_OLLAMA_DEFAULTS = [
    "1",            # LLM: Ollama
    "",             # base URL: default
    "1",            # model: codellama:13b
    "",             # Jira URL: skip
    "",             # GitHub PAT: skip
    "",             # Org name: default
    "",             # Industry: default
    "",             # Frameworks: default
]

_CLAUDE_INPUTS = [
    "2",                    # LLM: Claude
    "sk-ant-abc123",        # API key
    "1",                    # model: haiku
    "",                     # Jira: skip
    "",                     # GitHub: skip
    "My Bank",              # Org name
    "banking",              # Industry
    "SOX",                  # Frameworks
]

_OPENAI_INPUTS = [
    "3",                    # LLM: OpenAI
    "sk-openai-key",        # API key
    "n",                    # don't change model
    "",                     # Jira: skip
    "",                     # GitHub: skip
    "",                     # Org: default
    "",                     # Industry: default
    "",                     # Frameworks: default
]


# ============================================================
# _write_env
# ============================================================

class TestWriteEnv:
    def test_creates_file_with_entries(self, tmp_path):
        env = tmp_path / ".env"
        _write_env(env, {"FOO": "bar", "BAZ": "qux"})
        text = env.read_text()
        assert "FOO=bar" in text
        assert "BAZ=qux" in text

    def test_skips_existing_keys(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text("FOO=original\n")
        _write_env(env, {"FOO": "new", "EXTRA": "yes"})
        text = env.read_text()
        assert text.count("FOO=") == 1
        assert "FOO=original" in text
        assert "EXTRA=yes" in text

    def test_no_op_when_all_keys_present(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text("A=1\nB=2\n")
        _write_env(env, {"A": "x", "B": "y"})
        assert env.read_text() == "A=1\nB=2\n"

    def test_creates_parent_dir(self, tmp_path):
        env = tmp_path / "sub" / "dir" / ".env"
        _write_env(env, {"X": "y"})
        assert env.exists()

    def test_empty_entries_no_write(self, tmp_path):
        env = tmp_path / ".env"
        _write_env(env, {})
        assert not env.exists()


# ============================================================
# _ensure_gitignore
# ============================================================

class TestEnsureGitignore:
    def test_creates_gitignore_with_entry(self, tmp_path):
        env = tmp_path / ".env"
        _ensure_gitignore(env)
        gi = tmp_path / ".gitignore"
        assert gi.exists()
        assert ".env" in gi.read_text()

    def test_appends_to_existing_gitignore(self, tmp_path):
        gi = tmp_path / ".gitignore"
        gi.write_text("*.pyc\n")
        env = tmp_path / ".env"
        _ensure_gitignore(env)
        text = gi.read_text()
        assert "*.pyc" in text
        assert ".env" in text

    def test_does_not_duplicate_entry(self, tmp_path):
        gi = tmp_path / ".gitignore"
        gi.write_text(".env\n")
        env = tmp_path / ".env"
        _ensure_gitignore(env)
        assert gi.read_text().count(".env") == 1


# ============================================================
# _write_org_settings
# ============================================================

class TestWriteOrgSettings:
    def _llm(self, provider="ollama", model="codellama:13b",
             base_url="http://localhost:11434", api_key=None):
        return {"provider": provider, "model": model,
                "base_url": base_url, "api_key": api_key}

    def _org(self, name="Test Bank", industry="banking", frameworks=None):
        return {"org_name": name, "industry": industry,
                "frameworks": frameworks or ["SOX"]}

    def test_writes_yaml(self, tmp_path):
        path = tmp_path / "org_settings.yaml"
        _write_org_settings(path, self._llm(), self._org())
        assert path.exists()
        cfg = yaml.safe_load(path.read_text())
        assert cfg["org"]["name"] == "Test Bank"

    def test_llm_section_present(self, tmp_path):
        path = tmp_path / "org_settings.yaml"
        cfg = _write_org_settings(path, self._llm(), self._org())
        assert cfg["llm"]["provider"] == "ollama"
        assert cfg["llm"]["model"] == "codellama:13b"

    def test_base_url_included_for_ollama(self, tmp_path):
        path = tmp_path / "org_settings.yaml"
        cfg = _write_org_settings(path, self._llm(), self._org())
        assert "base_url" in cfg["llm"]

    def test_base_url_excluded_for_claude(self, tmp_path):
        path = tmp_path / "org_settings.yaml"
        llm = self._llm(provider="claude", model="claude-haiku-4-5-20251001",
                        base_url=None)
        cfg = _write_org_settings(path, llm, self._org())
        assert "base_url" not in cfg["llm"]

    def test_thresholds_present(self, tmp_path):
        path = tmp_path / "org_settings.yaml"
        cfg = _write_org_settings(path, self._llm(), self._org())
        assert cfg["thresholds"]["confidence_gate"] == 60

    def test_creates_parent_dirs(self, tmp_path):
        path = tmp_path / "deep" / "nested" / "org_settings.yaml"
        _write_org_settings(path, self._llm(), self._org())
        assert path.exists()


# ============================================================
# run_setup_wizard — Ollama path
# ============================================================

class TestWizardOllama:
    def test_ollama_default_model_in_config(self, tmp_path):
        cfg, _, _ = _wizard(_OLLAMA_DEFAULTS, tmp_path)
        assert cfg["llm"]["provider"] == "ollama"
        assert cfg["llm"]["model"] == "codellama:13b"

    def test_ollama_base_url_default(self, tmp_path):
        cfg, _, _ = _wizard(_OLLAMA_DEFAULTS, tmp_path)
        assert cfg["llm"]["base_url"] == "http://localhost:11434"

    def test_ollama_settings_file_written(self, tmp_path):
        _, settings, _ = _wizard(_OLLAMA_DEFAULTS, tmp_path)
        assert settings.exists()

    def test_ollama_env_not_written_without_key(self, tmp_path):
        _, _, env = _wizard(_OLLAMA_DEFAULTS, tmp_path)
        if env.exists():
            text = env.read_text()
            assert "ANTHROPIC_API_KEY" not in text
            assert "OPENAI_API_KEY" not in text

    def test_ollama_custom_model(self, tmp_path):
        inputs = [
            "1",                    # Ollama
            "",                     # default base URL
            "4",                    # custom model
            "my-custom-model:7b",   # custom model name
            "",                     # skip Jira
            "",                     # skip GitHub
            "",                     # org defaults
            "",
            "",
        ]
        cfg, _, _ = _wizard(inputs, tmp_path)
        assert cfg["llm"]["model"] == "my-custom-model:7b"

    def test_ollama_second_model_choice(self, tmp_path):
        inputs = ["1", "", "2", "", "", "", "", ""]
        cfg, _, _ = _wizard(inputs, tmp_path)
        assert cfg["llm"]["model"] == "deepseek-coder:6.7b"


# ============================================================
# run_setup_wizard — Claude path
# ============================================================

class TestWizardClaude:
    def test_claude_provider_in_config(self, tmp_path):
        cfg, _, _ = _wizard(_CLAUDE_INPUTS, tmp_path)
        assert cfg["llm"]["provider"] == "claude"

    def test_claude_model_haiku(self, tmp_path):
        cfg, _, _ = _wizard(_CLAUDE_INPUTS, tmp_path)
        assert cfg["llm"]["model"] == "claude-haiku-4-5-20251001"

    def test_claude_model_sonnet(self, tmp_path):
        inputs = ["2", "sk-ant-key", "2", "", "", "", "", ""]
        cfg, _, _ = _wizard(inputs, tmp_path)
        assert cfg["llm"]["model"] == "claude-sonnet-4-6"

    def test_claude_api_key_written_to_env(self, tmp_path):
        _, _, env = _wizard(_CLAUDE_INPUTS, tmp_path)
        assert env.exists()
        assert "ANTHROPIC_API_KEY=sk-ant-abc123" in env.read_text()

    def test_claude_no_base_url_in_config(self, tmp_path):
        cfg, _, _ = _wizard(_CLAUDE_INPUTS, tmp_path)
        assert "base_url" not in cfg["llm"]


# ============================================================
# run_setup_wizard — OpenAI path
# ============================================================

class TestWizardOpenAI:
    def test_openai_provider_in_config(self, tmp_path):
        cfg, _, _ = _wizard(_OPENAI_INPUTS, tmp_path)
        assert cfg["llm"]["provider"] == "openai"

    def test_openai_default_model(self, tmp_path):
        cfg, _, _ = _wizard(_OPENAI_INPUTS, tmp_path)
        assert cfg["llm"]["model"] == "gpt-4o-mini"

    def test_openai_api_key_written_to_env(self, tmp_path):
        _, _, env = _wizard(_OPENAI_INPUTS, tmp_path)
        assert env.exists()
        assert "OPENAI_API_KEY=sk-openai-key" in env.read_text()


# ============================================================
# run_setup_wizard — Jira and GitHub
# ============================================================

class TestWizardIntegrations:
    def test_jira_url_written_to_env(self, tmp_path):
        inputs = [
            "1", "", "1",                           # Ollama defaults
            "https://myorg.atlassian.net",          # Jira URL
            "my-jira-pat",                          # Jira PAT
            "",                                     # GitHub: skip
            "", "", "",                             # org defaults
        ]
        _, _, env = _wizard(inputs, tmp_path)
        text = env.read_text()
        assert "JIRA_BASE_URL=https://myorg.atlassian.net" in text
        assert "JIRA_PAT=my-jira-pat" in text

    def test_github_pat_written_to_env(self, tmp_path):
        inputs = [
            "1", "", "1",
            "",                         # Jira: skip
            "ghp_mygithubtoken",        # GitHub PAT
            "", "", "",
        ]
        _, _, env = _wizard(inputs, tmp_path)
        assert "GITHUB_PAT=ghp_mygithubtoken" in env.read_text()

    def test_jira_skip_not_in_env(self, tmp_path):
        _, _, env = _wizard(_OLLAMA_DEFAULTS, tmp_path)
        if env.exists():
            assert "JIRA_BASE_URL" not in env.read_text()

    def test_github_skip_not_in_env(self, tmp_path):
        _, _, env = _wizard(_OLLAMA_DEFAULTS, tmp_path)
        if env.exists():
            assert "GITHUB_PAT" not in env.read_text()


# ============================================================
# run_setup_wizard — Org profile
# ============================================================

class TestWizardOrgProfile:
    def test_org_name_default(self, tmp_path):
        cfg, _, _ = _wizard(_OLLAMA_DEFAULTS, tmp_path)
        assert cfg["org"]["name"] == "ABCD Bank Risk Technology"

    def test_org_industry_default(self, tmp_path):
        cfg, _, _ = _wizard(_OLLAMA_DEFAULTS, tmp_path)
        assert cfg["org"]["industry"] == "banking"

    def test_org_frameworks_default(self, tmp_path):
        cfg, _, _ = _wizard(_OLLAMA_DEFAULTS, tmp_path)
        assert cfg["org"]["compliance_frameworks"] == ["SOX"]

    def test_org_custom_values(self, tmp_path):
        inputs = [
            "1", "", "1",
            "", "",
            "Acme Insurance", "insurance", "SOX,GDPR",
        ]
        cfg, _, _ = _wizard(inputs, tmp_path)
        assert cfg["org"]["name"] == "Acme Insurance"
        assert cfg["org"]["industry"] == "insurance"
        assert "SOX" in cfg["org"]["compliance_frameworks"]
        assert "GDPR" in cfg["org"]["compliance_frameworks"]

    def test_multiple_frameworks_parsed(self, tmp_path):
        inputs = ["1", "", "1", "", "", "", "", "SOX, PCI-DSS, GDPR"]
        cfg, _, _ = _wizard(inputs, tmp_path)
        assert len(cfg["org"]["compliance_frameworks"]) == 3


# ============================================================
# gitignore and env idempotency
# ============================================================

class TestWizardFiles:
    def test_gitignore_created(self, tmp_path):
        _wizard(_OLLAMA_DEFAULTS, tmp_path)
        gi = tmp_path / ".gitignore"
        assert gi.exists()
        assert ".env" in gi.read_text()

    def test_settings_yaml_valid(self, tmp_path):
        _, settings, _ = _wizard(_OLLAMA_DEFAULTS, tmp_path)
        cfg = yaml.safe_load(settings.read_text())
        assert isinstance(cfg, dict)
        assert "org" in cfg
        assert "llm" in cfg

    def test_returns_config_dict(self, tmp_path):
        cfg, _, _ = _wizard(_OLLAMA_DEFAULTS, tmp_path)
        assert isinstance(cfg, dict)
        assert "org" in cfg
        assert "llm" in cfg
