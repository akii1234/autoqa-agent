"""
tests/unit/test_llm_provider.py
================================
Unit tests for core/llm_provider.py

No real HTTP calls — all network interactions are mocked via unittest.mock.

Run: pytest tests/unit/test_llm_provider.py -v
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from core.llm_provider import (
    ClaudeProvider,
    LLMProviderError,
    OllamaProvider,
    OpenAIProvider,
    _strip_fences,
    get_provider,
)


# ---------------------------------------------------------------------------
# Mock helpers
# ---------------------------------------------------------------------------

def _mock_response(status: int, body: dict | list) -> MagicMock:
    """Build a mock httpx Response-like object."""
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = body
    if status >= 400:
        from httpx import HTTPStatusError, Request, Response
        resp.raise_for_status.side_effect = HTTPStatusError(
            f"HTTP {status}", request=MagicMock(), response=resp
        )
    else:
        resp.raise_for_status.return_value = None
    return resp


def _mock_client(post_resp=None, get_resp=None) -> MagicMock:
    """
    Build a mock async context manager for httpx.AsyncClient.
    post_resp / get_resp are MagicMock response objects.
    """
    client = MagicMock()
    if post_resp is not None:
        client.post = AsyncMock(return_value=post_resp)
    if get_resp is not None:
        client.get = AsyncMock(return_value=get_resp)

    # Make it usable as `async with httpx.AsyncClient(...) as client:`
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=client)
    cm.__aexit__ = AsyncMock(return_value=False)
    return cm


def _connect_error_client() -> MagicMock:
    """AsyncClient whose post() raises ConnectError."""
    import httpx
    client = MagicMock()
    client.post = AsyncMock(side_effect=httpx.ConnectError("refused"))
    client.get  = AsyncMock(side_effect=httpx.ConnectError("refused"))
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=client)
    cm.__aexit__  = AsyncMock(return_value=False)
    return cm


# ---------------------------------------------------------------------------
# _strip_fences
# ---------------------------------------------------------------------------

class TestStripFences:
    def test_strips_json_fence(self):
        assert _strip_fences("```json\n{}\n```") == "{}"

    def test_strips_plain_fence(self):
        assert _strip_fences("```\n{}\n```") == "{}"

    def test_no_fence_unchanged(self):
        assert _strip_fences('{"key": "val"}') == '{"key": "val"}'

    def test_strips_surrounding_whitespace(self):
        assert _strip_fences('  {"key": "val"}  ') == '{"key": "val"}'


# ---------------------------------------------------------------------------
# OllamaProvider
# ---------------------------------------------------------------------------

class TestOllamaProviderComplete:
    @pytest.mark.asyncio
    async def test_sends_correct_post_body_and_returns_response(self):
        provider = OllamaProvider("http://localhost:11434", "codellama:13b")
        resp = _mock_response(200, {"response": "hello world"})
        cm = _mock_client(post_resp=resp)

        with patch("httpx.AsyncClient", return_value=cm):
            result = await provider.complete("test prompt", system="be concise")

        assert result == "hello world"
        # Verify correct URL + body
        call_kwargs = cm.__aenter__.return_value.post.call_args
        assert "/api/generate" in str(call_kwargs)
        body = call_kwargs.kwargs.get("json") or call_kwargs.args[1] if len(call_kwargs.args) > 1 else call_kwargs.kwargs["json"]
        assert body["model"] == "codellama:13b"
        assert body["prompt"] == "test prompt"
        assert body["stream"] is False
        assert body["system"] == "be concise"

    @pytest.mark.asyncio
    async def test_connection_error_raises_llm_provider_error(self):
        provider = OllamaProvider("http://localhost:11434", "codellama:13b")
        with patch("httpx.AsyncClient", return_value=_connect_error_client()):
            with pytest.raises(LLMProviderError, match="Ollama not reachable"):
                await provider.complete("test")

    @pytest.mark.asyncio
    async def test_complete_json_parses_valid_json(self):
        provider = OllamaProvider("http://localhost:11434", "codellama:13b")
        response_body = json.dumps({"key": "value"})

        with patch.object(provider, "complete", new=AsyncMock(return_value=response_body)):
            result = await provider.complete_json("generate json")

        assert result == {"key": "value"}

    @pytest.mark.asyncio
    async def test_complete_json_strips_fences(self):
        provider = OllamaProvider("http://localhost:11434", "codellama:13b")
        fenced = '```json\n{"status": "ok"}\n```'

        with patch.object(provider, "complete", new=AsyncMock(return_value=fenced)):
            result = await provider.complete_json("generate json")

        assert result == {"status": "ok"}

    @pytest.mark.asyncio
    async def test_complete_json_retries_on_bad_json_succeeds_second(self):
        provider = OllamaProvider("http://localhost:11434", "codellama:13b")
        call_count = 0

        async def _mock_complete(prompt, system=""):
            nonlocal call_count
            call_count += 1
            return "not valid json {{{" if call_count == 1 else '{"ok": true}'

        with patch.object(provider, "complete", side_effect=_mock_complete):
            result = await provider.complete_json("prompt")

        assert result == {"ok": True}
        assert call_count == 2

    @pytest.mark.asyncio
    async def test_complete_json_raises_after_three_failed_attempts(self):
        provider = OllamaProvider("http://localhost:11434", "codellama:13b")

        with patch.object(
            provider, "complete", new=AsyncMock(return_value="not json at all")
        ):
            with pytest.raises(LLMProviderError, match="JSON parse failed after 3 attempts"):
                await provider.complete_json("prompt")

    @pytest.mark.asyncio
    async def test_health_check_true_when_model_found(self):
        provider = OllamaProvider("http://localhost:11434", "codellama:13b")
        resp = _mock_response(200, {"models": [{"name": "codellama:13b"}]})
        cm = _mock_client(get_resp=resp)

        with patch("httpx.AsyncClient", return_value=cm):
            assert await provider.health_check() is True

    @pytest.mark.asyncio
    async def test_health_check_false_on_connection_error(self):
        provider = OllamaProvider("http://localhost:11434", "codellama:13b")
        with patch("httpx.AsyncClient", return_value=_connect_error_client()):
            assert await provider.health_check() is False

    @pytest.mark.asyncio
    async def test_health_check_false_when_model_not_in_list(self):
        provider = OllamaProvider("http://localhost:11434", "codellama:13b")
        resp = _mock_response(200, {"models": [{"name": "llama2:7b"}]})
        cm = _mock_client(get_resp=resp)

        with patch("httpx.AsyncClient", return_value=cm):
            assert await provider.health_check() is False


# ---------------------------------------------------------------------------
# ClaudeProvider
# ---------------------------------------------------------------------------

class TestClaudeProviderComplete:
    @pytest.mark.asyncio
    async def test_sends_correct_headers(self):
        provider = ClaudeProvider("test-api-key", "claude-haiku-4-5-20251001")
        resp = _mock_response(200, {"content": [{"text": "reply"}]})

        captured_kwargs: dict = {}

        async def _post(url, **kwargs):
            captured_kwargs.update(kwargs)
            return resp

        client = MagicMock()
        client.post = _post
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=client)
        cm.__aexit__ = AsyncMock(return_value=False)

        with patch("httpx.AsyncClient", return_value=cm):
            await provider.complete("hello")

        headers = captured_kwargs.get("headers", {})
        assert headers.get("x-api-key") == "test-api-key"
        assert headers.get("anthropic-version") == "2023-06-01"

    @pytest.mark.asyncio
    async def test_extracts_text_from_content(self):
        provider = ClaudeProvider("key", "claude-haiku-4-5-20251001")
        resp = _mock_response(200, {"content": [{"text": "the answer"}]})
        cm = _mock_client(post_resp=resp)

        with patch("httpx.AsyncClient", return_value=cm):
            result = await provider.complete("question")

        assert result == "the answer"

    @pytest.mark.asyncio
    async def test_raises_on_401(self):
        provider = ClaudeProvider("bad-key", "claude-haiku-4-5-20251001")
        resp = _mock_response(401, {"error": "unauthorized"})
        cm = _mock_client(post_resp=resp)

        with patch("httpx.AsyncClient", return_value=cm):
            with pytest.raises(LLMProviderError, match="Invalid Anthropic API key"):
                await provider.complete("test")

    @pytest.mark.asyncio
    async def test_raises_on_429(self):
        provider = ClaudeProvider("key", "claude-haiku-4-5-20251001")
        resp = _mock_response(429, {"error": "rate limit"})
        cm = _mock_client(post_resp=resp)

        with patch("httpx.AsyncClient", return_value=cm):
            with pytest.raises(LLMProviderError, match="rate limit"):
                await provider.complete("test")

    @pytest.mark.asyncio
    async def test_complete_json_retry_logic(self):
        provider = ClaudeProvider("key", "claude-haiku-4-5-20251001")
        call_count = 0

        async def _mock(prompt, system=""):
            nonlocal call_count
            call_count += 1
            return "invalid {{json" if call_count == 1 else '{"parsed": true}'

        with patch.object(provider, "complete", side_effect=_mock):
            result = await provider.complete_json("prompt")

        assert result == {"parsed": True}

    @pytest.mark.asyncio
    async def test_health_check_true_on_200(self):
        provider = ClaudeProvider("key", "model")
        resp = _mock_response(200, {"models": []})
        cm = _mock_client(get_resp=resp)

        with patch("httpx.AsyncClient", return_value=cm):
            assert await provider.health_check() is True

    @pytest.mark.asyncio
    async def test_health_check_false_on_error(self):
        provider = ClaudeProvider("key", "model")
        with patch("httpx.AsyncClient", return_value=_connect_error_client()):
            assert await provider.health_check() is False


# ---------------------------------------------------------------------------
# OpenAIProvider
# ---------------------------------------------------------------------------

class TestOpenAIProviderComplete:
    @pytest.mark.asyncio
    async def test_sends_messages_array_with_system_and_user(self):
        provider = OpenAIProvider("sk-test", "gpt-4o-mini")
        captured_body: dict = {}

        async def _post(url, **kwargs):
            captured_body.update(kwargs.get("json", {}))
            return _mock_response(200, {
                "choices": [{"message": {"content": "reply"}}]
            })

        client = MagicMock()
        client.post = _post
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=client)
        cm.__aexit__ = AsyncMock(return_value=False)

        with patch("httpx.AsyncClient", return_value=cm):
            await provider.complete("user msg", system="be helpful")

        messages = captured_body["messages"]
        assert messages[0] == {"role": "system", "content": "be helpful"}
        assert messages[1] == {"role": "user", "content": "user msg"}

    @pytest.mark.asyncio
    async def test_skips_system_message_when_empty(self):
        provider = OpenAIProvider("sk-test", "gpt-4o-mini")
        captured_body: dict = {}

        async def _post(url, **kwargs):
            captured_body.update(kwargs.get("json", {}))
            return _mock_response(200, {
                "choices": [{"message": {"content": "reply"}}]
            })

        client = MagicMock()
        client.post = _post
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=client)
        cm.__aexit__ = AsyncMock(return_value=False)

        with patch("httpx.AsyncClient", return_value=cm):
            await provider.complete("user msg", system="")

        messages = captured_body["messages"]
        assert len(messages) == 1
        assert messages[0]["role"] == "user"

    @pytest.mark.asyncio
    async def test_extracts_choices_content(self):
        provider = OpenAIProvider("sk-test", "gpt-4o-mini")
        resp = _mock_response(200, {
            "choices": [{"message": {"content": "the answer"}}]
        })
        cm = _mock_client(post_resp=resp)

        with patch("httpx.AsyncClient", return_value=cm):
            result = await provider.complete("question")

        assert result == "the answer"

    @pytest.mark.asyncio
    async def test_complete_json_retry_logic(self):
        provider = OpenAIProvider("sk-test", "gpt-4o-mini")
        call_count = 0

        async def _mock(prompt, system=""):
            nonlocal call_count
            call_count += 1
            return "bad json" if call_count < 3 else '{"result": "ok"}'

        with patch.object(provider, "complete", side_effect=_mock):
            result = await provider.complete_json("p")

        assert result == {"result": "ok"}


# ---------------------------------------------------------------------------
# get_provider()
# ---------------------------------------------------------------------------

class TestGetProvider:
    def _write_settings(self, tmp_path: Path, llm: dict | None = None) -> Path:
        data: dict = {"org": {"name": "Test"}}
        if llm is not None:
            data["llm"] = llm
        path = tmp_path / "org_settings.yaml"
        path.write_text(yaml.dump(data))
        return path

    def test_returns_ollama_provider(self, tmp_path):
        settings = self._write_settings(tmp_path, {
            "provider": "ollama",
            "model": "codellama:13b",
            "base_url": "http://localhost:11434",
            "temperature": 0.2,
            "timeout_seconds": 30,
        })
        with patch("core.llm_provider._ORG_SETTINGS_PATH", settings):
            p = get_provider()
        assert isinstance(p, OllamaProvider)
        assert p.model == "codellama:13b"

    def test_returns_claude_provider(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        settings = self._write_settings(tmp_path, {
            "provider": "claude",
            "model": "claude-haiku-4-5-20251001",
            "temperature": 0.2,
            "timeout_seconds": 60,
        })
        with patch("core.llm_provider._ORG_SETTINGS_PATH", settings):
            p = get_provider()
        assert isinstance(p, ClaudeProvider)
        assert p.api_key == "test-key"

    def test_returns_openai_provider(self, tmp_path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-open-key")
        settings = self._write_settings(tmp_path, {
            "provider": "openai",
            "model": "gpt-4o-mini",
            "temperature": 0.2,
            "timeout_seconds": 60,
        })
        with patch("core.llm_provider._ORG_SETTINGS_PATH", settings):
            p = get_provider()
        assert isinstance(p, OpenAIProvider)
        assert p.api_key == "sk-open-key"

    def test_raises_when_claude_env_missing(self, tmp_path, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        settings = self._write_settings(tmp_path, {
            "provider": "claude", "model": "claude-haiku-4-5-20251001"
        })
        with patch("core.llm_provider._ORG_SETTINGS_PATH", settings):
            with pytest.raises(LLMProviderError, match="ANTHROPIC_API_KEY"):
                get_provider()

    def test_raises_when_openai_env_missing(self, tmp_path, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        settings = self._write_settings(tmp_path, {
            "provider": "openai", "model": "gpt-4o-mini"
        })
        with patch("core.llm_provider._ORG_SETTINGS_PATH", settings):
            with pytest.raises(LLMProviderError, match="OPENAI_API_KEY"):
                get_provider()

    def test_raises_for_unknown_provider(self, tmp_path):
        settings = self._write_settings(tmp_path, {
            "provider": "unknown_llm", "model": "model"
        })
        with patch("core.llm_provider._ORG_SETTINGS_PATH", settings):
            with pytest.raises(LLMProviderError, match="Unknown provider"):
                get_provider()

    def test_defaults_to_ollama_when_llm_section_missing(self, tmp_path):
        settings = self._write_settings(tmp_path, llm=None)
        with patch("core.llm_provider._ORG_SETTINGS_PATH", settings):
            p = get_provider()
        assert isinstance(p, OllamaProvider)
        assert p.base_url == "http://localhost:11434"
        assert p.model == "codellama:13b"
