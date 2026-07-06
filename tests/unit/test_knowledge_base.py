"""
tests/unit/test_knowledge_base.py
===================================
Unit tests for core/knowledge_base.py

All VectorStoreProvider and DocumentProvider interactions are mocked.
org_settings.yaml is written to tmp_path — no real file reads.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from core.document_provider import Document, DocumentProviderError
from core.knowledge_base import (
    KnowledgeBase,
    _docs_to_retrieved_chunks,
    get_knowledge_base,
)
from core.vector_store_provider import RetrievedChunk


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

def _write_settings(tmp_path: Path, kb_section: dict | None = None) -> Path:
    """Write a minimal org_settings.yaml; include knowledge_base section if given."""
    data: dict = {"org": {"name": "Test Bank"}}
    if kb_section is not None:
        data["knowledge_base"] = kb_section
    path = tmp_path / "org_settings.yaml"
    path.write_text(yaml.dump(data))
    return path


def _kb_section(sources: list[dict] | None = None) -> dict:
    return {
        "vector_store":    {"provider": "faiss"},
        "embedding_model": {"provider": "sentence_transformers", "model": "all-MiniLM-L6-v2"},
        "sources":         sources or [],
    }


def _mock_vs(chunk_count: int = 0, query_result: list | None = None,
             healthy: bool = True) -> MagicMock:
    """Build a mock VectorStoreProvider with async methods."""
    vs = MagicMock()
    vs.index        = AsyncMock()
    vs.query        = AsyncMock(return_value=query_result or [])
    vs.delete_source = AsyncMock()
    vs.health_check = AsyncMock(return_value=healthy)
    vs.chunk_count  = MagicMock(return_value=chunk_count)
    return vs


def _mock_provider(docs: list[Document] | None = None,
                   errors: list[str] | None = None,
                   raise_on_load: Exception | None = None) -> MagicMock:
    """Build a mock DocumentProvider."""
    provider = MagicMock()
    if raise_on_load:
        provider.load = AsyncMock(side_effect=raise_on_load)
    else:
        provider.load = AsyncMock(return_value=docs or [])
    # errors is a property — use PropertyMock via configure_mock
    type(provider).errors = MagicMock(return_value=errors or [])
    # Make .errors work as a plain attribute access too
    provider.errors = errors or []
    return provider


def _doc(text: str = "hello world " * 5, source: str = "doc.pdf",
         url: str | None = "file:///doc.pdf") -> Document:
    return Document(
        text=text,
        source_document=source,
        source_url=url,
        metadata={"page": 1, "chunk_index": 0},
    )


def _chunk(text: str = "chunk text", source: str = "doc.pdf",
           score: float = 0.85) -> RetrievedChunk:
    return RetrievedChunk(text=text, source_document=source, relevance_score=score)


# ============================================================
# KnowledgeBase initialisation
# ============================================================

class TestKnowledgeBaseInit:
    def test_configured_true_when_kb_section_present(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        kb = KnowledgeBase(org_settings_path=settings)
        assert kb.configured is True

    def test_configured_false_when_kb_section_absent(self, tmp_path):
        settings = _write_settings(tmp_path, kb_section=None)
        kb = KnowledgeBase(org_settings_path=settings)
        assert kb.configured is False

    def test_configured_false_when_settings_file_missing(self, tmp_path):
        kb = KnowledgeBase(org_settings_path=tmp_path / "no_file.yaml")
        assert kb.configured is False

    def test_sources_populated_from_config(self, tmp_path):
        sources = [
            {"type": "pdf", "path": "docs/"},
            {"type": "text", "path": "notes/"},
        ]
        settings = _write_settings(tmp_path, _kb_section(sources=sources))
        kb = KnowledgeBase(org_settings_path=settings)
        assert len(kb._sources) == 2
        assert kb._sources[0]["type"] == "pdf"
        assert kb._sources[1]["type"] == "text"

    def test_yaml_parse_error_sets_configured_false(self, tmp_path):
        settings = tmp_path / "org_settings.yaml"
        settings.write_text("this: is: invalid: yaml: {{{{")
        kb = KnowledgeBase(org_settings_path=settings)
        assert kb.configured is False

    def test_yaml_parse_error_appended_to_errors(self, tmp_path):
        settings = tmp_path / "org_settings.yaml"
        settings.write_text("this: is: invalid: yaml: {{{{")
        kb = KnowledgeBase(org_settings_path=settings)
        assert len(kb.errors) >= 1

    def test_injected_vector_store_used(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)
        assert kb._vector_store is vs

    def test_empty_sources_list_when_none_in_config(self, tmp_path):
        section = {"vector_store": {"provider": "faiss"}, "embedding_model": {}}
        settings = _write_settings(tmp_path, section)
        kb = KnowledgeBase(org_settings_path=settings)
        assert kb._sources == []


# ============================================================
# index_all_sources()
# ============================================================

class TestIndexAllSources:
    @pytest.mark.asyncio
    async def test_calls_get_document_provider_for_each_source(self, tmp_path):
        sources = [{"type": "text", "path": "a/"}, {"type": "text", "path": "b/"}]
        settings = _write_settings(tmp_path, _kb_section(sources=sources))
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        mock_provider = _mock_provider(docs=[_doc()])
        with patch("core.knowledge_base.get_document_provider", return_value=mock_provider) as mock_factory:
            await kb.index_all_sources()

        assert mock_factory.call_count == 2

    @pytest.mark.asyncio
    async def test_calls_provider_load_for_each_source(self, tmp_path):
        sources = [{"type": "text", "path": "a/"}]
        settings = _write_settings(tmp_path, _kb_section(sources=sources))
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        mock_provider = _mock_provider(docs=[_doc()])
        with patch("core.knowledge_base.get_document_provider", return_value=mock_provider):
            await kb.index_all_sources()

        mock_provider.load.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_calls_vector_store_index_with_chunks(self, tmp_path):
        sources = [{"type": "text", "path": "a/"}]
        settings = _write_settings(tmp_path, _kb_section(sources=sources))
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        docs = [_doc("word " * 20, "doc.pdf"), _doc("text " * 20, "doc2.pdf")]
        mock_provider = _mock_provider(docs=docs)
        with patch("core.knowledge_base.get_document_provider", return_value=mock_provider):
            await kb.index_all_sources()

        vs.index.assert_awaited_once()
        indexed_chunks = vs.index.call_args.args[0]
        assert len(indexed_chunks) == 2
        assert all(isinstance(c, RetrievedChunk) for c in indexed_chunks)

    @pytest.mark.asyncio
    async def test_returns_correct_summary(self, tmp_path):
        sources = [{"type": "text", "path": "a/"}, {"type": "text", "path": "b/"}]
        settings = _write_settings(tmp_path, _kb_section(sources=sources))
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        mock_provider = _mock_provider(docs=[_doc(), _doc()])
        with patch("core.knowledge_base.get_document_provider", return_value=mock_provider):
            result = await kb.index_all_sources()

        assert result["sources_processed"] == 2
        assert result["documents_indexed"] == 4  # 2 docs × 2 sources

    @pytest.mark.asyncio
    async def test_provider_errors_collected_in_summary(self, tmp_path):
        sources = [{"type": "text", "path": "a/"}]
        settings = _write_settings(tmp_path, _kb_section(sources=sources))
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        mock_provider = _mock_provider(docs=[_doc()], errors=["file unreadable"])
        with patch("core.knowledge_base.get_document_provider", return_value=mock_provider):
            result = await kb.index_all_sources()

        assert "file unreadable" in result["errors"]

    @pytest.mark.asyncio
    async def test_one_source_fails_other_still_indexed(self, tmp_path):
        sources = [{"type": "text", "path": "a/"}, {"type": "text", "path": "b/"}]
        settings = _write_settings(tmp_path, _kb_section(sources=sources))
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        good_provider = _mock_provider(docs=[_doc()])
        bad_provider  = _mock_provider(raise_on_load=RuntimeError("disk error"))

        call_count = 0
        def _factory(cfg):
            nonlocal call_count
            call_count += 1
            return bad_provider if call_count == 1 else good_provider

        with patch("core.knowledge_base.get_document_provider", side_effect=_factory):
            result = await kb.index_all_sources()

        assert result["sources_processed"] == 2
        assert result["documents_indexed"] == 1
        assert len(result["errors"]) >= 1

    @pytest.mark.asyncio
    async def test_empty_sources_returns_zeros(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section(sources=[]))
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.index_all_sources()

        assert result == {"sources_processed": 0, "documents_indexed": 0, "errors": []}
        vs.index.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_not_configured_returns_zeros(self, tmp_path):
        settings = _write_settings(tmp_path, kb_section=None)
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.index_all_sources()

        assert result == {"sources_processed": 0, "documents_indexed": 0, "errors": []}
        vs.index.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_document_provider_error_on_creation_collected(self, tmp_path):
        sources = [{"type": "unknown_type"}]
        settings = _write_settings(tmp_path, _kb_section(sources=sources))
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        # Patch so factory raises DocumentProviderError
        with patch(
            "core.knowledge_base.get_document_provider",
            side_effect=DocumentProviderError("Unknown source type"),
        ):
            result = await kb.index_all_sources()

        assert result["sources_processed"] == 0
        assert len(result["errors"]) >= 1


# ============================================================
# index_source()
# ============================================================

class TestIndexSource:
    @pytest.mark.asyncio
    async def test_indexes_single_source(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        mock_provider = _mock_provider(docs=[_doc(), _doc()])
        with patch("core.knowledge_base.get_document_provider", return_value=mock_provider):
            result = await kb.index_source({"type": "text", "path": "a/"})

        assert result["sources_processed"] == 1
        assert result["documents_indexed"] == 2
        vs.index.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_returns_correct_summary_dict_keys(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        mock_provider = _mock_provider(docs=[_doc()])
        with patch("core.knowledge_base.get_document_provider", return_value=mock_provider):
            result = await kb.index_source({"type": "text", "path": "a/"})

        assert "sources_processed" in result
        assert "documents_indexed" in result
        assert "errors" in result

    @pytest.mark.asyncio
    async def test_load_error_appended_not_raised(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        mock_provider = _mock_provider(raise_on_load=RuntimeError("io error"))
        with patch("core.knowledge_base.get_document_provider", return_value=mock_provider):
            result = await kb.index_source({"type": "text", "path": "a/"})

        assert len(result["errors"]) >= 1
        assert result["documents_indexed"] == 0


# ============================================================
# query()
# ============================================================

class TestQuery:
    @pytest.mark.asyncio
    async def test_calls_vector_store_query(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        chunks = [_chunk("result A"), _chunk("result B")]
        vs = _mock_vs(query_result=chunks)
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.query("CTR threshold", top_k=5)

        vs.query.assert_awaited_once_with("CTR threshold", top_k=5)
        assert result == chunks

    @pytest.mark.asyncio
    async def test_returns_all_chunks_above_min_score(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        chunks = [
            _chunk(score=0.90),
            _chunk(score=0.65),
            _chunk(score=0.45),
        ]
        vs = _mock_vs(query_result=chunks)
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.query("test", min_score=0.70)

        assert len(result) == 1
        assert result[0].relevance_score == 0.90

    @pytest.mark.asyncio
    async def test_min_score_zero_returns_all(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        chunks = [_chunk(score=0.1), _chunk(score=0.9)]
        vs = _mock_vs(query_result=chunks)
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.query("test", min_score=0.0)
        assert len(result) == 2

    @pytest.mark.asyncio
    async def test_not_configured_returns_empty_list(self, tmp_path):
        settings = _write_settings(tmp_path, kb_section=None)
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.query("anything")

        assert result == []
        vs.query.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_vector_store_raises_returns_empty_list(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs()
        vs.query = AsyncMock(side_effect=RuntimeError("index corrupt"))
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.query("test")

        assert result == []

    @pytest.mark.asyncio
    async def test_vector_store_raises_appends_to_errors(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs()
        vs.query = AsyncMock(side_effect=RuntimeError("index corrupt"))
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        await kb.query("test")

        assert len(kb.errors) >= 1

    @pytest.mark.asyncio
    async def test_empty_result_returns_empty_list(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs(query_result=[])
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.query("test")
        assert result == []


# ============================================================
# delete_source()
# ============================================================

class TestDeleteSource:
    @pytest.mark.asyncio
    async def test_calls_vector_store_delete_source(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        await kb.delete_source("old_doc.pdf")

        vs.delete_source.assert_awaited_once_with("old_doc.pdf")

    @pytest.mark.asyncio
    async def test_vector_store_error_appended_not_raised(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs()
        vs.delete_source = AsyncMock(side_effect=RuntimeError("write error"))
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        # Must not raise
        await kb.delete_source("doc.pdf")

        assert len(kb.errors) >= 1


# ============================================================
# status()
# ============================================================

class TestStatus:
    @pytest.mark.asyncio
    async def test_configured_true_healthy_store(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs(chunk_count=42, healthy=True)
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.status()

        assert result["configured"] is True
        assert result["chunk_count"] == 42
        assert result["vector_store_healthy"] is True

    @pytest.mark.asyncio
    async def test_configured_false_returns_zeros(self, tmp_path):
        settings = _write_settings(tmp_path, kb_section=None)
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.status()

        assert result["configured"] is False
        assert result["chunk_count"] == 0
        assert result["vector_store_healthy"] is False

    @pytest.mark.asyncio
    async def test_unhealthy_store_reflects_in_status(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs(healthy=False)
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.status()

        assert result["vector_store_healthy"] is False

    @pytest.mark.asyncio
    async def test_sources_list_in_status(self, tmp_path):
        sources = [{"type": "pdf", "path": "docs/"}]
        settings = _write_settings(tmp_path, _kb_section(sources=sources))
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.status()

        assert len(result["sources"]) == 1
        assert result["sources"][0]["type"] == "pdf"

    @pytest.mark.asyncio
    async def test_errors_in_status(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs()
        vs.query = AsyncMock(side_effect=RuntimeError("broken"))
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)
        await kb.query("test")  # generates an error

        result = await kb.status()

        assert len(result["errors"]) >= 1


# ============================================================
# health_check()
# ============================================================

class TestHealthCheck:
    @pytest.mark.asyncio
    async def test_configured_and_healthy_returns_true(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs(healthy=True)
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        assert await kb.health_check() is True

    @pytest.mark.asyncio
    async def test_not_configured_returns_false(self, tmp_path):
        settings = _write_settings(tmp_path, kb_section=None)
        vs = _mock_vs()
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        assert await kb.health_check() is False

    @pytest.mark.asyncio
    async def test_configured_but_unhealthy_store_returns_false(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs(healthy=False)
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        assert await kb.health_check() is False

    @pytest.mark.asyncio
    async def test_exception_in_health_check_returns_false(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs()
        vs.health_check = AsyncMock(side_effect=Exception("timeout"))
        kb = KnowledgeBase(org_settings_path=settings, vector_store=vs)

        result = await kb.health_check()
        assert result is False


# ============================================================
# _docs_to_retrieved_chunks()
# ============================================================

class TestDocsToRetrievedChunks:
    def test_converts_document_to_retrieved_chunk(self):
        doc = _doc("hello world " * 5, "guide.pdf", "file:///guide.pdf")
        chunks = _docs_to_retrieved_chunks([doc])

        assert len(chunks) == 1
        c = chunks[0]
        assert c.text == doc.text
        assert c.source_document == "guide.pdf"

    def test_relevance_score_set_to_zero(self):
        chunks = _docs_to_retrieved_chunks([_doc()])
        assert chunks[0].relevance_score == 0.0

    def test_source_url_included_in_metadata(self):
        doc = _doc(url="https://example.com/doc")
        chunks = _docs_to_retrieved_chunks([doc])
        assert chunks[0].metadata["source_url"] == "https://example.com/doc"

    def test_source_url_none_still_in_metadata(self):
        doc = Document(text="text", source_document="x", source_url=None)
        chunks = _docs_to_retrieved_chunks([doc])
        assert "source_url" in chunks[0].metadata
        assert chunks[0].metadata["source_url"] is None

    def test_original_metadata_preserved(self):
        doc = _doc()
        doc.metadata["page"] = 7
        chunks = _docs_to_retrieved_chunks([doc])
        assert chunks[0].metadata["page"] == 7

    def test_empty_list_returns_empty(self):
        assert _docs_to_retrieved_chunks([]) == []

    def test_multiple_docs_all_converted(self):
        docs = [_doc(source=f"doc{i}.pdf") for i in range(5)]
        chunks = _docs_to_retrieved_chunks(docs)
        assert len(chunks) == 5
        sources = [c.source_document for c in chunks]
        assert sources == [f"doc{i}.pdf" for i in range(5)]


# ============================================================
# get_knowledge_base() factory
# ============================================================

class TestGetKnowledgeBase:
    def test_returns_knowledge_base_instance(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        result = get_knowledge_base(org_settings_path=settings)
        assert isinstance(result, KnowledgeBase)

    def test_passes_org_settings_path(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        kb = get_knowledge_base(org_settings_path=settings)
        assert kb._org_settings_path == settings

    def test_passes_vector_store(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        vs = _mock_vs()
        kb = get_knowledge_base(org_settings_path=settings, vector_store=vs)
        assert kb._vector_store is vs

    def test_configured_true_when_kb_section_present(self, tmp_path):
        settings = _write_settings(tmp_path, _kb_section())
        kb = get_knowledge_base(org_settings_path=settings)
        assert kb.configured is True
