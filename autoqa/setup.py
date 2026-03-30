"""
autoqa/setup.py
===============
Interactive first-time setup wizard for AutoQA Agent.

Called by: autoqa setup
Writes:    config/org_settings.yaml  and  .env
No agents, no LLM calls — pure interactive I/O.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import click
import yaml

from config.settings import ORG_SETTINGS_PATH, ROOT

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_OLLAMA_MODELS = {
    "1": "codellama:13b",
    "2": "deepseek-coder:6.7b",
    "3": "mistral:7b",
}

_CLAUDE_MODELS = {
    "1": "claude-haiku-4-5-20251001",
    "2": "claude-sonnet-4-6",
}

_DEFAULT_ORG_NAME   = "ABCD Bank Risk Technology"
_DEFAULT_INDUSTRY   = "banking"
_DEFAULT_FRAMEWORKS = ["SOX"]


# ---------------------------------------------------------------------------
# Display helpers
# ---------------------------------------------------------------------------

def _banner(title: str, subtitle: str = "") -> None:
    width = 49
    click.echo("\n╔" + "═" * width + "╗")
    click.echo("║" + title.center(width) + "║")
    if subtitle:
        click.echo("║" + subtitle.center(width) + "║")
    click.echo("╚" + "═" * width + "╝\n")


def _completion_banner(provider: str, model: str,
                       jira_ok: bool, github_ok: bool,
                       org_name: str) -> None:
    width = 49
    jira_str   = "configured" if jira_ok   else "skipped"
    github_str = "configured" if github_ok else "skipped"

    lines = [
        ("  Setup complete!",             True),
        (None,                            False),   # divider
        (f"  LLM:    {provider} / {model}", False),
        (f"  Jira:   {jira_str}",          False),
        (f"  GitHub: {github_str}",        False),
        (f"  Org:    {org_name}",          False),
        (None,                            False),
        ("  Run your first test:",        False),
        ("  autoqa run --jira PROJ-123 --git <pr-url>", False),
    ]

    click.echo("\n╔" + "═" * width + "╗")
    click.echo("║" + "  Setup complete!".center(width) + "║")
    click.echo("╠" + "═" * width + "╣")
    click.echo("║" + f"  LLM:    {provider} / {model}".ljust(width) + "║")
    click.echo("║" + f"  Jira:   {jira_str}".ljust(width) + "║")
    click.echo("║" + f"  GitHub: {github_str}".ljust(width) + "║")
    click.echo("║" + f"  Org:    {org_name}".ljust(width) + "║")
    click.echo("╠" + "═" * width + "╣")
    click.echo("║" + "  Run your first test:".ljust(width) + "║")
    click.echo("║" + "  autoqa run --jira PROJ-123 --git <pr-url>".ljust(width) + "║")
    click.echo("╚" + "═" * width + "╝\n")


# ---------------------------------------------------------------------------
# Connection checkers (wrapped so tests can skip via skip_connection_check)
# ---------------------------------------------------------------------------

def _check_ollama(base_url: str, model: str) -> None:
    """Check Ollama is reachable and model exists. Prints warnings only."""
    try:
        import httpx
        resp = httpx.get(f"{base_url.rstrip('/')}/api/tags", timeout=5)
        resp.raise_for_status()
        tags = resp.json()
        model_names = [m.get("name", "") for m in tags.get("models", [])]
        if not any(model in name for name in model_names):
            click.echo(
                f"  ⚠  Model {model!r} not found — run: ollama pull {model}"
            )
        else:
            click.echo(f"  Ollama connection: ✓  (model {model!r} available)")
    except Exception:
        click.echo(
            f"  ⚠  Ollama not reachable at {base_url} — "
            "config saved but verify Ollama is running before use."
        )


def _check_jira(jira_url: str, pat: str) -> bool:
    """Returns True if Jira connection succeeds."""
    try:
        import httpx
        resp = httpx.get(
            f"{jira_url.rstrip('/')}/rest/api/3/myself",
            headers={"Authorization": f"Bearer {pat}"},
            timeout=10,
        )
        if resp.status_code < 400:
            click.echo("  Jira connection: ✓")
            return True
    except Exception:
        pass
    click.echo("  Jira connection: ✗ (saved anyway)")
    return False


def _check_github(pat: str) -> None:
    """Check GitHub PAT is valid. Prints result."""
    try:
        import httpx
        resp = httpx.get(
            "https://api.github.com/user",
            headers={"Authorization": f"Bearer {pat}"},
            timeout=10,
        )
        if resp.status_code < 400:
            login = resp.json().get("login", "unknown")
            click.echo(f"  GitHub connection: ✓ (authenticated as {login})")
            return
    except Exception:
        pass
    click.echo("  GitHub connection: ✗ (saved anyway)")


# ---------------------------------------------------------------------------
# Step implementations
# ---------------------------------------------------------------------------

def _step_llm_provider(skip_connection_check: bool) -> dict:
    """Step 2: LLM provider selection. Returns provider config dict."""
    click.echo("Which LLM provider do you want to use?\n")
    click.echo("  1. Ollama  (local, zero data egress — recommended for regulated orgs)")
    click.echo("  2. Claude  (Anthropic API)")
    click.echo("  3. OpenAI  (OpenAI API)\n")

    choice = None
    for attempt in range(3):
        raw = click.prompt("Choice", default="1")
        if raw.strip() in ("1", "2", "3"):
            choice = raw.strip()
            break
        click.echo(f"  Invalid choice {raw!r} — please enter 1, 2 or 3.")
    if choice is None:
        click.echo("  Defaulting to Ollama (local).")
        choice = "1"

    if choice == "1":
        return _step_ollama(skip_connection_check)
    if choice == "2":
        return _step_claude()
    return _step_openai()


def _step_ollama(skip_connection_check: bool) -> dict:
    base_url = click.prompt(
        "Ollama base URL", default="http://localhost:11434"
    ).strip() or "http://localhost:11434"

    click.echo("\n  1. codellama:13b   (recommended — best for test generation)")
    click.echo("  2. deepseek-coder:6.7b  (faster, lower RAM)")
    click.echo("  3. mistral:7b      (good general purpose)")
    click.echo("  4. Enter custom model name\n")

    model_choice = click.prompt("Model choice", default="1").strip()
    if model_choice in _OLLAMA_MODELS:
        model = _OLLAMA_MODELS[model_choice]
    else:
        model = click.prompt("Custom model name").strip() or "codellama:13b"

    if not skip_connection_check:
        _check_ollama(base_url, model)

    return {"provider": "ollama", "model": model, "base_url": base_url, "api_key": None}


def _step_claude() -> dict:
    api_key = click.prompt("Anthropic API key", hide_input=True, default="").strip()
    if api_key and not api_key.startswith("sk-ant-"):
        click.echo("  ⚠  Key does not look like an Anthropic key (expected 'sk-ant-…').")

    click.echo("\n  1. claude-haiku-4-5-20251001   (fast, cost-efficient — recommended)")
    click.echo("  2. claude-sonnet-4-6           (best quality)\n")
    model_choice = click.prompt("Model choice", default="1").strip()
    model = _CLAUDE_MODELS.get(model_choice, "claude-haiku-4-5-20251001")

    return {"provider": "claude", "model": model, "base_url": None, "api_key": api_key}


def _step_openai() -> dict:
    api_key = click.prompt("OpenAI API key", hide_input=True, default="").strip()
    if api_key and not api_key.startswith("sk-"):
        click.echo("  ⚠  Key does not look like an OpenAI key (expected 'sk-…').")

    change_model = click.confirm("Default model is gpt-4o-mini. Change it?", default=False)
    model = "gpt-4o-mini"
    if change_model:
        model = click.prompt("Model name", default="gpt-4o-mini").strip() or "gpt-4o-mini"

    return {"provider": "openai", "model": model, "base_url": None, "api_key": api_key}


def _step_jira(skip_connection_check: bool) -> dict:
    """Step 3: Jira integration. Returns {jira_url, jira_pat} or {}."""
    click.echo("\nConfigure Jira integration (press Enter to skip)")
    jira_url = click.prompt(
        "Jira base URL (e.g. https://your-org.atlassian.net)",
        default="",
    ).strip()
    if not jira_url:
        return {}

    jira_pat = click.prompt("Jira Personal Access Token", hide_input=True, default="").strip()
    if jira_pat and not skip_connection_check:
        _check_jira(jira_url, jira_pat)

    return {"jira_url": jira_url, "jira_pat": jira_pat}


def _step_github(skip_connection_check: bool) -> dict:
    """Step 4: GitHub integration. Returns {github_pat} or {}."""
    click.echo("\nConfigure GitHub integration (press Enter to skip)")
    github_pat = click.prompt(
        "GitHub Personal Access Token", hide_input=True, default=""
    ).strip()
    if not github_pat:
        return {}

    if not (github_pat.startswith("ghp_") or github_pat.startswith("github_pat_")):
        click.echo("  ⚠  Token does not look like a GitHub PAT (expected 'ghp_…' or 'github_pat_…').")

    if not skip_connection_check:
        _check_github(github_pat)

    return {"github_pat": github_pat}


def _step_org_profile() -> dict:
    """Step 5: Org profile. Returns {org_name, industry, frameworks}."""
    click.echo("")
    org_name = click.prompt(
        "Organisation name", default=_DEFAULT_ORG_NAME
    ).strip() or _DEFAULT_ORG_NAME

    industry = click.prompt(
        "Industry [banking/healthcare/fintech/insurance/other]",
        default=_DEFAULT_INDUSTRY,
    ).strip() or _DEFAULT_INDUSTRY

    raw_frameworks = click.prompt(
        "Compliance frameworks (comma-separated)",
        default="SOX",
    ).strip()
    frameworks = [f.strip() for f in raw_frameworks.split(",") if f.strip()] or _DEFAULT_FRAMEWORKS

    return {"org_name": org_name, "industry": industry, "frameworks": frameworks}


# ---------------------------------------------------------------------------
# File writers
# ---------------------------------------------------------------------------

def _write_org_settings(path: Path, llm: dict, org: dict) -> dict:
    """Build and write org_settings.yaml. Returns the config dict."""
    cfg: dict = {
        "org": {
            "name":                   org["org_name"],
            "industry":               org["industry"],
            "compliance_frameworks":  org["frameworks"],
        },
        "reporting": {
            "currency":      "USD",
            "report_header": "AutoQA Agent",
        },
        "thresholds": {
            "confidence_gate": 60,
            "cc_priority":     10,
            "cvss_critical":   9.0,
        },
        "llm": {
            "provider":         llm["provider"],
            "model":            llm["model"],
            "temperature":      0.2,
            "timeout_seconds":  60,
        },
    }
    if llm.get("base_url"):
        cfg["llm"]["base_url"] = llm["base_url"]

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.dump(cfg, default_flow_style=False, sort_keys=False))
    return cfg


def _write_env(path: Path, entries: dict[str, str]) -> None:
    """Append entries to .env, skipping keys already present."""
    existing_keys: set[str] = set()
    existing_lines: list[str] = []

    if path.exists():
        existing_lines = path.read_text().splitlines()
        for line in existing_lines:
            m = re.match(r"^([A-Z0-9_]+)=", line)
            if m:
                existing_keys.add(m.group(1))

    new_lines = [f"{k}={v}" for k, v in entries.items() if k not in existing_keys]
    if not new_lines:
        return

    content = "\n".join(existing_lines)
    if content and not content.endswith("\n"):
        content += "\n"
    content += "\n".join(new_lines) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def _ensure_gitignore(env_path: Path) -> None:
    """Add .env to .gitignore in the same directory as env_path if not already there."""
    gitignore = env_path.parent / ".gitignore"
    entry = ".env"

    if gitignore.exists():
        lines = gitignore.read_text().splitlines()
        if any(line.strip() == entry for line in lines):
            return
        updated = "\n".join(lines)
        if updated and not updated.endswith("\n"):
            updated += "\n"
        updated += entry + "\n"
        gitignore.write_text(updated)
    else:
        gitignore.write_text(entry + "\n")


# ---------------------------------------------------------------------------
# Main wizard entry point
# ---------------------------------------------------------------------------

def run_setup_wizard(
    org_settings_path: Path | None = None,
    env_path:          Path | None = None,
    skip_connection_check: bool = False,
) -> dict:
    """
    Interactive first-time setup wizard.
    Returns final config dict that was written to org_settings.yaml.

    Args:
        org_settings_path: override for testing (default: config/org_settings.yaml)
        env_path:          override for testing (default: .env in repo root)
        skip_connection_check: skip live connectivity checks (for testing and CI)
    """
    settings_path = org_settings_path or ORG_SETTINGS_PATH
    dot_env_path  = env_path          or (ROOT / ".env")

    # Step 1 — Welcome
    _banner(
        "AutoQA Agent — First-time Setup",
        "Compliance-aware test generation platform",
    )

    # Step 2 — LLM provider
    llm = _step_llm_provider(skip_connection_check)

    # Step 3 — Jira
    jira = _step_jira(skip_connection_check)

    # Step 4 — GitHub
    github = _step_github(skip_connection_check)

    # Step 5 — Org profile
    org = _step_org_profile()

    # Step 6 — Write config
    cfg = _write_org_settings(settings_path, llm, org)

    env_entries: dict[str, str] = {}
    if llm["provider"] == "claude" and llm.get("api_key"):
        env_entries["ANTHROPIC_API_KEY"] = llm["api_key"]
    if llm["provider"] == "openai" and llm.get("api_key"):
        env_entries["OPENAI_API_KEY"] = llm["api_key"]
    if jira.get("jira_url"):
        env_entries["JIRA_BASE_URL"] = jira["jira_url"]
    if jira.get("jira_pat"):
        env_entries["JIRA_PAT"] = jira["jira_pat"]
    if github.get("github_pat"):
        env_entries["GITHUB_PAT"] = github["github_pat"]

    if env_entries:
        _write_env(dot_env_path, env_entries)

    _ensure_gitignore(dot_env_path)

    # Step 7 — Completion banner
    _completion_banner(
        provider=llm["provider"],
        model=llm["model"],
        jira_ok=bool(jira),
        github_ok=bool(github),
        org_name=org["org_name"],
    )

    return cfg
