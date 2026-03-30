"""
core/llm_provider.py
====================
Abstract LLM interface for AutoQA.

All agents call get_provider() and use the LLMProvider interface.
No agent ever imports Ollama, Anthropic, or OpenAI libraries directly.

Zero data egress: default provider is OllamaProvider (local only).
"""

from __future__ import annotations

import json
import logging
import os
from abc import ABC, abstractmethod
from pathlib import Path

import httpx
import yaml

log = logging.getLogger(__name__)

_ORG_SETTINGS_PATH = Path(__file__).parent.parent / "config" / "org_settings.yaml"

_JSON_FENCE_SYSTEM_SUFFIX = (
    "\nRespond with valid JSON only. No markdown, no explanation."
)


# ---------------------------------------------------------------------------
# Error type
# ---------------------------------------------------------------------------

class LLMProviderError(Exception):
    """Raised when a provider call fails unrecoverably."""
    pass


# ---------------------------------------------------------------------------
# Abstract base
# ---------------------------------------------------------------------------

class LLMProvider(ABC):

    @abstractmethod
    async def complete(self, prompt: str, system: str = "") -> str:
        """Send prompt, return raw text response."""
        ...

    @abstractmethod
    async def complete_json(self, prompt: str, system: str = "") -> dict:
        """
        Send prompt, return parsed JSON dict.
        Provider retries up to 3 attempts on JSON parse failure before raising.
        System prompt instructs the model to return only valid JSON.
        """
        ...

    @abstractmethod
    async def health_check(self) -> bool:
        """Return True if the provider is reachable and the model is available."""
        ...


# ---------------------------------------------------------------------------
# JSON helpers shared by all providers
# ---------------------------------------------------------------------------

def _strip_fences(text: str) -> str:
    """Remove markdown code fences from LLM JSON responses."""
    text = text.strip()
    if text.startswith("```"):
        text = text[3:]
        if text.startswith("json"):
            text = text[4:]
        # Remove closing fence
        idx = text.rfind("```")
        if idx != -1:
            text = text[:idx]
    return text.strip()


async def _json_retry(
    complete_fn,
    prompt: str,
    system: str,
    max_attempts: int = 3,
) -> dict:
    """Shared retry loop for all providers: try up to max_attempts to get valid JSON."""
    augmented_system = system + _JSON_FENCE_SYSTEM_SUFFIX
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            raw = await complete_fn(prompt, augmented_system)
            return json.loads(_strip_fences(raw))
        except (json.JSONDecodeError, ValueError) as exc:
            log.debug("JSON parse attempt %d failed: %s", attempt, exc)
            last_exc = exc
    raise LLMProviderError(
        f"JSON parse failed after {max_attempts} attempts: {last_exc}"
    )


# ---------------------------------------------------------------------------
# OllamaProvider
# ---------------------------------------------------------------------------

class OllamaProvider(LLMProvider):
    """
    Local Ollama instance. Default provider. Zero data egress.
    Reads base_url and model from org_settings.yaml llm section.
    Falls back to: base_url=http://localhost:11434, model=codellama:13b
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        temperature: float = 0.2,
        timeout: int = 60,
    ) -> None:
        self.base_url    = base_url.rstrip("/")
        self.model       = model
        self.temperature = temperature
        self.timeout     = timeout

    async def complete(self, prompt: str, system: str = "") -> str:
        body: dict = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": self.temperature},
        }
        if system:
            body["system"] = system
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(
                    f"{self.base_url}/api/generate",
                    json=body,
                )
                resp.raise_for_status()
                return resp.json()["response"]
        except httpx.ConnectError as exc:
            raise LLMProviderError(f"Ollama not reachable: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            raise LLMProviderError(
                f"Ollama HTTP error {exc.response.status_code}"
            ) from exc

    async def complete_json(self, prompt: str, system: str = "") -> dict:
        return await _json_retry(self.complete, prompt, system)

    async def health_check(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(f"{self.base_url}/api/tags")
                if resp.status_code != 200:
                    return False
                models = [m["name"] for m in resp.json().get("models", [])]
                return any(self.model in name for name in models)
        except Exception:
            return False


# ---------------------------------------------------------------------------
# ClaudeProvider
# ---------------------------------------------------------------------------

class ClaudeProvider(LLMProvider):
    """
    Anthropic Claude API. For teams where cloud LLMs are permitted.
    Reads api_key from ANTHROPIC_API_KEY env var.
    Default model: claude-haiku-4-5-20251001
    """

    def __init__(
        self,
        api_key: str,
        model: str,
        temperature: float = 0.2,
        timeout: int = 60,
    ) -> None:
        self.api_key     = api_key
        self.model       = model
        self.temperature = temperature
        self.timeout     = timeout
        self._base_url   = "https://api.anthropic.com/v1"

    async def complete(self, prompt: str, system: str = "") -> str:
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        body: dict = {
            "model": self.model,
            "max_tokens": 4096,
            "temperature": self.temperature,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            body["system"] = system
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(
                    f"{self._base_url}/messages",
                    headers=headers,
                    json=body,
                )
        except httpx.ConnectError as exc:
            raise LLMProviderError(f"Anthropic not reachable: {exc}") from exc

        if resp.status_code == 401:
            raise LLMProviderError("Invalid Anthropic API key")
        if resp.status_code == 429:
            raise LLMProviderError("Anthropic rate limit hit")
        if resp.status_code >= 400:
            raise LLMProviderError(f"Anthropic API error {resp.status_code}")

        return resp.json()["content"][0]["text"]

    async def complete_json(self, prompt: str, system: str = "") -> dict:
        return await _json_retry(self.complete, prompt, system)

    async def health_check(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(
                    f"{self._base_url}/models",
                    headers={
                        "x-api-key": self.api_key,
                        "anthropic-version": "2023-06-01",
                    },
                )
                return resp.status_code == 200
        except Exception:
            return False


# ---------------------------------------------------------------------------
# OpenAIProvider
# ---------------------------------------------------------------------------

class OpenAIProvider(LLMProvider):
    """
    OpenAI API. Optional provider.
    Reads api_key from OPENAI_API_KEY env var.
    Default model: gpt-4o-mini
    """

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        temperature: float = 0.2,
        timeout: int = 60,
    ) -> None:
        self.api_key     = api_key
        self.model       = model
        self.temperature = temperature
        self.timeout     = timeout
        self._base_url   = "https://api.openai.com/v1"

    async def complete(self, prompt: str, system: str = "") -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        body = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": 4096,
            "messages": messages,
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(
                    f"{self._base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=body,
                )
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"]
        except httpx.ConnectError as exc:
            raise LLMProviderError(f"OpenAI not reachable: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            raise LLMProviderError(
                f"OpenAI API error {exc.response.status_code}"
            ) from exc

    async def complete_json(self, prompt: str, system: str = "") -> dict:
        return await _json_retry(self.complete, prompt, system)

    async def health_check(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(
                    f"{self._base_url}/models",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
                return resp.status_code == 200
        except Exception:
            return False


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def get_provider() -> LLMProvider:
    """
    Read config/org_settings.yaml → llm section.
    Return the correct provider instance.

    Provider selection:
      "ollama"  → OllamaProvider(base_url, model, temperature, timeout)
      "claude"  → ClaudeProvider(ANTHROPIC_API_KEY env var, model, ...)
      "openai"  → OpenAIProvider(OPENAI_API_KEY env var, model, ...)
      unknown   → raise LLMProviderError

    If llm section is missing → default to Ollama
      with base_url=http://localhost:11434, model=codellama:13b
    """
    # Read settings
    llm_cfg: dict = {}
    if _ORG_SETTINGS_PATH.exists():
        try:
            data = yaml.safe_load(_ORG_SETTINGS_PATH.read_text()) or {}
            llm_cfg = data.get("llm", {}) or {}
        except Exception as exc:
            log.warning("Could not read org_settings.yaml: %s — using Ollama defaults", exc)

    provider_name = llm_cfg.get("provider", "ollama").lower()
    model         = llm_cfg.get("model", "codellama:13b")
    temperature   = float(llm_cfg.get("temperature", 0.2))
    timeout       = int(llm_cfg.get("timeout_seconds", 60))

    if provider_name == "ollama":
        base_url = llm_cfg.get("base_url", "http://localhost:11434")
        return OllamaProvider(base_url, model, temperature, timeout)

    if provider_name == "claude":
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not api_key:
            raise LLMProviderError(
                "Provider 'claude' requires ANTHROPIC_API_KEY environment variable to be set."
            )
        claude_model = model if model != "codellama:13b" else "claude-haiku-4-5-20251001"
        return ClaudeProvider(api_key, claude_model, temperature, timeout)

    if provider_name == "openai":
        api_key = os.environ.get("OPENAI_API_KEY", "")
        if not api_key:
            raise LLMProviderError(
                "Provider 'openai' requires OPENAI_API_KEY environment variable to be set."
            )
        openai_model = model if model != "codellama:13b" else "gpt-4o-mini"
        return OpenAIProvider(api_key, openai_model, temperature, timeout)

    raise LLMProviderError(f"Unknown provider: {provider_name!r}")
