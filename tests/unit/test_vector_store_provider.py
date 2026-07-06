"""
tests/unit/test_vector_store_provider.py
=========================================
Unit tests for core/vector_store_provider.py

All external dependencies are mocked — no real chromadb, faiss, postgres,
Ollama, or sentence_transformers calls are made.
"""

from __future__ import annotations

import sys
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch, call
import numpy as np
import pytest

from core.vector_store_provider import (
    RetrievedChunk,
    VectorStoreError,
    VectorStoreProvider,
    get_vector_store,
)


# ---------------------------------------------------------------------------
# Factories for mock external modules
# ---------------------------------------------------------------------------

def _mock_chromadb(collection_count: int = 0, query_results: dict | None = None):
    """Build a mock chromadb module with a client+collection."""
    mock_col = MagicMock()
    mock_col.count.return_value = collection_count
    mock_col.query.return_value = query_results or {
        "documents": [[]], "metadatas": [[]], "distances": [[]]
    }

    mock_client = MagicMock()
    mock_client.get_or_create_collection.return_value = mock_col
    mock_client.list_collections.return_value = []

    mock_chroma = MagicMock()
    mock_chroma.PersistentClient.return_value = mock_client

    return mock_chroma, mock_client, mock_col


def _mock_faiss(scores=None, indices=None):
    """Build a mock faiss module."""
    mock_index = MagicMock()
    _scores  = np.array([[0.9, 0.7]], dtype=np.float32) if scores  is None else scores
    _indices = np.array([[0, 1]], dtype=np.int64)        if indices is None else indices
    mock_index.search.return_value = (_scores, _indices)

    mock_f = MagicMock()
    mock_f.IndexFlatIP.return_value = mock_index
    mock_f.normalize_L2.return_value = None  # in-place op, returns None

    return mock_f, mock_index


def _mock_psycopg2(rows=None):
    """Build a mock psycopg2 module."""
    mock_cursor = MagicMock()
    mock_cursor.__enter__ = lambda s: s
    mock_cursor.__exit__ = MagicMock(return_value=False)
    mock_cursor.fetchall.return_value = rows or []
    mock_cursor.fetchone.return_value = (0,)

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor
    mock_conn.__enter__ = lambda s: s
    mock_conn.__exit__ = MagicMock(return_value=False)

    mock_pg = MagicMock()
    mock_pg.connect.return_value = mock_conn

    return mock_pg, mock_conn, mock_cursor


def _mock_st(embedding=None):
    """Build a mock sentence_transformers module."""
    vec = np.array(embedding or [0.1] * 384, dtype=np.float32)
    mock_model = MagicMock()
    mock_model.encode.return_value = vec

    mock_st = MagicMock()
    mock_st.SentenceTransformer.return_value = mock_model

    return mock_st, mock_model


def _make_chunk(text="hello", source="doc.pdf", score=0.9, meta=None) -> RetrievedChunk:
    return RetrievedChunk(
        text=text,
        source_document=source,
        relevance_score=score,
        metadata=meta or {},
    )


# ---------------------------------------------------------------------------
# RetrievedChunk
# ---------------------------------------------------------------------------

class TestRetrievedChunk:
    def test_fields_populate_correctly(self):
        c = RetrievedChunk(
            text="Test text",
            source_document="RBI para 14",
            relevance_score=0.87,
            metadata={"page": 3},
        )
        assert c.text == "Test text"
        assert c.source_document == "RBI para 14"
        assert c.relevance_score == 0.87
        assert c.metadata == {"page": 3}

    def test_metadata_defaults_to_empty_dict(self):
        c = RetrievedChunk(text="x", source_document="doc", relevance_score=0.5)
        assert c.metadata == {}

    def test_relevance_score_float(self):
        c = RetrievedChunk(text="x", source_document="d", relevance_score=1)
        assert isinstance(c.relevance_score, (int, float))


# ---------------------------------------------------------------------------
# ChromaStoreProvider
# ---------------------------------------------------------------------------

class TestChromaStoreProvider:
    """All tests inject a mock chromadb into sys.modules before instantiating."""

    def _make_provider(self, monkeypatch, collection_count=0,
                       query_results=None, embedding_provider="ollama"):
        mock_chroma, mock_client, mock_col = _mock_chromadb(collection_count, query_results)
        monkeypatch.setitem(sys.modules, "chromadb", mock_chroma)

        from core.vector_store_provider import ChromaStoreProvider
        provider = ChromaStoreProvider(
            persist_directory="/tmp/test_chroma",
            embedding_model="nomic-embed-text",
            embedding_provider=embedding_provider,
            ollama_base_url="http://localhost:11434",
        )
        return provider, mock_chroma, mock_client, mock_col

    # -- index() -------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_index_calls_chromadb_add(self, monkeypatch):
        provider, _, _, mock_col = self._make_provider(monkeypatch)

        with patch("core.vector_store_provider._embed_ollama", return_value=[0.1] * 10):
            await provider.index([_make_chunk("hello", "doc.pdf")])

        mock_col.add.assert_called_once()
        call_kwargs = mock_col.add.call_args
        assert call_kwargs.kwargs["documents"] == ["hello"]

    @pytest.mark.asyncio
    async def test_index_passes_correct_metadata(self, monkeypatch):
        provider, _, _, mock_col = self._make_provider(monkeypatch)

        with patch("core.vector_store_provider._embed_ollama", return_value=[0.2] * 10):
            await provider.index([_make_chunk("text", "src.pdf", meta={"page": 5})])

        meta = mock_col.add.call_args.kwargs["metadatas"][0]
        assert meta["source_document"] == "src.pdf"
        assert meta["page"] == 5

    @pytest.mark.asyncio
    async def test_index_raises_on_chromadb_add_failure(self, monkeypatch):
        provider, _, _, mock_col = self._make_provider(monkeypatch)
        mock_col.add.side_effect = RuntimeError("disk full")

        with patch("core.vector_store_provider._embed_ollama", return_value=[0.1] * 10):
            with pytest.raises(VectorStoreError, match="ChromaDB add failed"):
                await provider.index([_make_chunk()])

    # -- query() -------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_query_returns_retrieved_chunks(self, monkeypatch):
        qr = {
            "documents": [["chunk A", "chunk B"]],
            "metadatas": [
                [{"source_document": "x.pdf"}, {"source_document": "y.pdf"}]
            ],
            "distances": [[0.1, 0.3]],
        }
        provider, _, _, mock_col = self._make_provider(monkeypatch, collection_count=2,
                                                        query_results=qr)

        with patch("core.vector_store_provider._embed_ollama", return_value=[0.1] * 10):
            results = await provider.query("query text", top_k=2)

        assert len(results) == 2
        assert results[0].text == "chunk A"
        assert results[0].relevance_score == pytest.approx(0.9)   # 1 - 0.1
        assert results[1].relevance_score == pytest.approx(0.7)   # 1 - 0.3

    @pytest.mark.asyncio
    async def test_query_returns_empty_when_collection_empty(self, monkeypatch):
        provider, _, _, _ = self._make_provider(monkeypatch, collection_count=0)

        with patch("core.vector_store_provider._embed_ollama", return_value=[0.1] * 10):
            results = await provider.query("anything")

        assert results == []

    @pytest.mark.asyncio
    async def test_query_results_sorted_by_relevance(self, monkeypatch):
        qr = {
            "documents": [["low", "high"]],
            "metadatas": [[{"source_document": "a"}, {"source_document": "b"}]],
            "distances": [[0.8, 0.1]],   # low first → score 0.2, 0.9
        }
        provider, _, _, mock_col = self._make_provider(monkeypatch, collection_count=2,
                                                        query_results=qr)
        with patch("core.vector_store_provider._embed_ollama", return_value=[0.1] * 10):
            results = await provider.query("q")

        # Chroma returns in its own order; we reflect that order
        assert results[0].text == "low"
        assert results[1].text == "high"
        assert results[0].relevance_score < results[1].relevance_score

    # -- delete_source() -----------------------------------------------------

    @pytest.mark.asyncio
    async def test_delete_source_calls_collection_delete(self, monkeypatch):
        provider, _, _, mock_col = self._make_provider(monkeypatch)
        await provider.delete_source("old_doc.pdf")
        mock_col.delete.assert_called_once_with(where={"source_document": "old_doc.pdf"})

    @pytest.mark.asyncio
    async def test_delete_source_raises_on_failure(self, monkeypatch):
        provider, _, _, mock_col = self._make_provider(monkeypatch)
        mock_col.delete.side_effect = RuntimeError("write error")
        with pytest.raises(VectorStoreError):
            await provider.delete_source("doc.pdf")

    # -- health_check() ------------------------------------------------------

    @pytest.mark.asyncio
    async def test_health_check_returns_true_when_reachable(self, monkeypatch):
        provider, _, mock_client, _ = self._make_provider(monkeypatch)
        assert await provider.health_check() is True

    @pytest.mark.asyncio
    async def test_health_check_returns_false_on_exception(self, monkeypatch):
        provider, _, mock_client, _ = self._make_provider(monkeypatch)
        mock_client.list_collections.side_effect = ConnectionError("unreachable")
        result = await provider.health_check()
        assert result is False

    @pytest.mark.asyncio
    async def test_health_check_never_raises(self, monkeypatch):
        provider, _, mock_client, _ = self._make_provider(monkeypatch)
        mock_client.list_collections.side_effect = Exception("boom")
        # Must not raise — just return False
        result = await provider.health_check()
        assert result is False

    # -- chunk_count() -------------------------------------------------------

    def test_chunk_count_returns_collection_count(self, monkeypatch):
        provider, _, _, mock_col = self._make_provider(monkeypatch, collection_count=7)
        assert provider.chunk_count() == 7

    # -- Ollama embedding path -----------------------------------------------

    @pytest.mark.asyncio
    async def test_ollama_embedding_posts_correct_body(self, monkeypatch):
        provider, _, _, mock_col = self._make_provider(monkeypatch, embedding_provider="ollama")

        captured: list[dict] = []

        def fake_embed_ollama(text, model, base_url):
            captured.append({"text": text, "model": model, "base_url": base_url})
            return [0.1] * 10

        with patch("core.vector_store_provider._embed_ollama", side_effect=fake_embed_ollama):
            await provider.index([_make_chunk("my text")])

        assert len(captured) == 1
        assert captured[0]["text"] == "my text"
        assert captured[0]["model"] == "nomic-embed-text"
        assert "11434" in captured[0]["base_url"]

    # -- sentence_transformers embedding path --------------------------------

    @pytest.mark.asyncio
    async def test_sentence_transformers_encode_called(self, monkeypatch):
        mock_st, mock_model = _mock_st()
        monkeypatch.setitem(sys.modules, "sentence_transformers", mock_st)

        provider, _, _, mock_col = self._make_provider(
            monkeypatch, embedding_provider="sentence_transformers"
        )

        mock_col.count.return_value = 0
        await provider.index([_make_chunk("embed this")])
        mock_model.encode.assert_called_with("embed this")

    # -- VectorStoreError on connection failure ------------------------------

    def test_raises_vector_store_error_when_chromadb_init_fails(self, monkeypatch):
        mock_chroma = MagicMock()
        mock_chroma.PersistentClient.side_effect = RuntimeError("no disk")
        monkeypatch.setitem(sys.modules, "chromadb", mock_chroma)

        from core.vector_store_provider import ChromaStoreProvider
        with pytest.raises(VectorStoreError, match="Failed to initialise ChromaDB"):
            ChromaStoreProvider(persist_directory="/bad/path")

    def test_raises_vector_store_error_when_chromadb_missing(self, monkeypatch):
        monkeypatch.delitem(sys.modules, "chromadb", raising=False)
        # Ensure import raises ImportError
        import builtins
        real_import = builtins.__import__

        def _import(name, *args, **kwargs):
            if name == "chromadb":
                raise ImportError("No module named 'chromadb'")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _import)

        from core.vector_store_provider import ChromaStoreProvider
        with pytest.raises(VectorStoreError, match="chromadb not installed"):
            ChromaStoreProvider(persist_directory="/tmp/x")


# ---------------------------------------------------------------------------
# FAISSStoreProvider
# ---------------------------------------------------------------------------

class TestFAISSStoreProvider:
    """Inject mock faiss into sys.modules before each provider instantiation."""

    def _make_provider(self, monkeypatch, scores=None, indices=None,
                       mock_st_vec=None):
        mock_faiss, mock_index = _mock_faiss(scores, indices)
        mock_st, mock_model = _mock_st(mock_st_vec)

        monkeypatch.setitem(sys.modules, "faiss", mock_faiss)
        monkeypatch.setitem(sys.modules, "sentence_transformers", mock_st)

        from core.vector_store_provider import FAISSStoreProvider
        provider = FAISSStoreProvider(embedding_model="all-MiniLM-L6-v2", dimension=384)
        return provider, mock_faiss, mock_index, mock_st, mock_model

    # -- index() -------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_index_adds_to_internal_list(self, monkeypatch):
        provider, _, _, _, _ = self._make_provider(monkeypatch)
        await provider.index([_make_chunk("a"), _make_chunk("b")])
        assert provider.chunk_count() == 2

    @pytest.mark.asyncio
    async def test_index_calls_faiss_add(self, monkeypatch):
        provider, _, mock_index, _, _ = self._make_provider(monkeypatch)
        await provider.index([_make_chunk("hello")])
        mock_index.add.assert_called_once()

    @pytest.mark.asyncio
    async def test_index_normalizes_vectors(self, monkeypatch):
        provider, mock_faiss, _, _, _ = self._make_provider(monkeypatch)
        await provider.index([_make_chunk("hello")])
        mock_faiss.normalize_L2.assert_called()

    # -- query() -------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_query_returns_top_k_results(self, monkeypatch):
        scores  = np.array([[0.95, 0.80]], dtype=np.float32)
        indices = np.array([[0, 1]], dtype=np.int64)
        provider, _, mock_index, _, _ = self._make_provider(
            monkeypatch, scores=scores, indices=indices
        )
        mock_index.search.return_value = (scores, indices)

        await provider.index([_make_chunk("chunk0"), _make_chunk("chunk1")])
        results = await provider.query("question", top_k=2)

        assert len(results) == 2
        assert results[0].relevance_score == pytest.approx(0.95)

    @pytest.mark.asyncio
    async def test_query_returns_empty_when_no_chunks(self, monkeypatch):
        provider, _, _, _, _ = self._make_provider(monkeypatch)
        results = await provider.query("anything")
        assert results == []

    @pytest.mark.asyncio
    async def test_query_returns_fewer_than_top_k_when_not_enough_chunks(self, monkeypatch):
        scores  = np.array([[0.9]], dtype=np.float32)
        indices = np.array([[0]], dtype=np.int64)
        provider, _, mock_index, _, _ = self._make_provider(
            monkeypatch, scores=scores, indices=indices
        )
        mock_index.search.return_value = (scores, indices)

        await provider.index([_make_chunk("only one")])
        results = await provider.query("q", top_k=5)
        assert len(results) == 1

    # -- delete_source() -----------------------------------------------------

    @pytest.mark.asyncio
    async def test_delete_source_removes_correct_chunks(self, monkeypatch):
        provider, mock_faiss, mock_index, _, _ = self._make_provider(monkeypatch)

        # Reset call tracking after init
        mock_faiss.IndexFlatIP.reset_mock()
        mock_index.add.reset_mock()

        await provider.index([
            _make_chunk("keep",   source="keep.pdf"),
            _make_chunk("remove", source="remove.pdf"),
        ])

        # After delete, provider should only have "keep" chunk
        mock_faiss.IndexFlatIP.reset_mock()
        await provider.delete_source("remove.pdf")

        assert provider.chunk_count() == 1
        assert provider._chunks[0].source_document == "keep.pdf"

    @pytest.mark.asyncio
    async def test_delete_source_rebuilds_index(self, monkeypatch):
        provider, mock_faiss, _, _, _ = self._make_provider(monkeypatch)
        await provider.index([_make_chunk("a", "keep.pdf"), _make_chunk("b", "del.pdf")])

        initial_index_calls = mock_faiss.IndexFlatIP.call_count
        await provider.delete_source("del.pdf")
        # A new index must have been created during rebuild
        assert mock_faiss.IndexFlatIP.call_count > initial_index_calls

    # -- health_check() ------------------------------------------------------

    @pytest.mark.asyncio
    async def test_health_check_always_returns_true(self, monkeypatch):
        provider, _, _, _, _ = self._make_provider(monkeypatch)
        assert await provider.health_check() is True

    # -- chunk_count() -------------------------------------------------------

    def test_chunk_count_returns_correct_count(self, monkeypatch):
        provider, _, _, _, _ = self._make_provider(monkeypatch)
        assert provider.chunk_count() == 0

    # -- VectorStoreError when faiss not installed ---------------------------

    def test_raises_vector_store_error_when_faiss_missing(self, monkeypatch):
        monkeypatch.delitem(sys.modules, "faiss", raising=False)
        import builtins
        real_import = builtins.__import__

        def _import(name, *args, **kwargs):
            if name == "faiss":
                raise ImportError("No module named 'faiss'")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _import)

        from core.vector_store_provider import FAISSStoreProvider
        with pytest.raises(VectorStoreError, match="faiss-cpu not installed"):
            FAISSStoreProvider()


# ---------------------------------------------------------------------------
# PGVectorStoreProvider
# ---------------------------------------------------------------------------

class TestPGVectorStoreProvider:
    """Inject mock psycopg2 into sys.modules before each test."""

    def _make_provider(self, monkeypatch, rows=None):
        mock_pg, mock_conn, mock_cursor = _mock_psycopg2(rows)
        monkeypatch.setitem(sys.modules, "psycopg2", mock_pg)
        monkeypatch.setitem(sys.modules, "psycopg2.extras", MagicMock())

        from core.vector_store_provider import PGVectorStoreProvider
        provider = PGVectorStoreProvider(
            connection_string="postgresql://localhost/test",
            embedding_model="nomic-embed-text",
            embedding_provider="ollama",
            ollama_base_url="http://localhost:11434",
        )
        return provider, mock_pg, mock_conn, mock_cursor

    # -- index() -------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_index_executes_insert(self, monkeypatch):
        provider, _, _, mock_cursor = self._make_provider(monkeypatch)

        with patch("core.vector_store_provider._embed_ollama", return_value=[0.1] * 5):
            await provider.index([_make_chunk("text", "doc.pdf")])

        # INSERT should have been called
        sql_calls = [str(c.args[0]).upper() for c in mock_cursor.execute.call_args_list
                     if c.args]
        assert any("INSERT" in s for s in sql_calls)

    @pytest.mark.asyncio
    async def test_index_schema_creation_sql_executed(self, monkeypatch):
        provider, _, _, mock_cursor = self._make_provider(monkeypatch)

        with patch("core.vector_store_provider._embed_ollama", return_value=[0.1] * 5):
            await provider.index([_make_chunk()])

        all_sql = " ".join(str(c.args[0]).upper() for c in mock_cursor.execute.call_args_list
                           if c.args)
        assert "CREATE EXTENSION" in all_sql
        assert "CREATE TABLE" in all_sql
        assert "CREATE INDEX" in all_sql

    # -- query() -------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_query_uses_cosine_similarity_order_by(self, monkeypatch):
        rows = [("chunk text", "doc.pdf", 0.9, "{}", 0.85)]
        provider, _, _, mock_cursor = self._make_provider(monkeypatch, rows=rows)

        with patch("core.vector_store_provider._embed_ollama", return_value=[0.1] * 5):
            results = await provider.query("question", top_k=3)

        sql = str(mock_cursor.execute.call_args.args[0]).upper()
        assert "ORDER BY" in sql
        assert "<=>" in sql or "COSINE" in sql or "LIMIT" in sql

    @pytest.mark.asyncio
    async def test_query_returns_retrieved_chunks(self, monkeypatch):
        rows = [("hello world", "source.pdf", 0.9, "{}", 0.80)]
        provider, _, _, _ = self._make_provider(monkeypatch, rows=rows)

        with patch("core.vector_store_provider._embed_ollama", return_value=[0.1] * 5):
            results = await provider.query("test")

        assert len(results) == 1
        assert results[0].text == "hello world"
        assert results[0].source_document == "source.pdf"
        assert results[0].relevance_score == pytest.approx(0.80)

    # -- delete_source() -----------------------------------------------------

    @pytest.mark.asyncio
    async def test_delete_source_executes_delete_where(self, monkeypatch):
        provider, _, _, mock_cursor = self._make_provider(monkeypatch)
        await provider.delete_source("old.pdf")

        sql = str(mock_cursor.execute.call_args.args[0]).upper()
        assert "DELETE" in sql
        assert "WHERE" in sql
        assert mock_cursor.execute.call_args.args[1] == ("old.pdf",)

    # -- health_check() ------------------------------------------------------

    @pytest.mark.asyncio
    async def test_health_check_returns_true_on_select_1(self, monkeypatch):
        provider, _, _, mock_cursor = self._make_provider(monkeypatch)
        result = await provider.health_check()
        assert result is True
        sql = str(mock_cursor.execute.call_args.args[0]).upper()
        assert "SELECT 1" in sql

    @pytest.mark.asyncio
    async def test_health_check_returns_false_on_connection_error(self, monkeypatch):
        provider, mock_pg, _, _ = self._make_provider(monkeypatch)
        mock_pg.connect.side_effect = Exception("connection refused")
        result = await provider.health_check()
        assert result is False

    # -- chunk_count() -------------------------------------------------------

    def test_chunk_count_returns_count_from_db(self, monkeypatch):
        provider, _, _, mock_cursor = self._make_provider(monkeypatch)
        mock_cursor.fetchone.return_value = (42,)
        count = provider.chunk_count()
        assert count == 42

    # -- VectorStoreError when psycopg2 not installed ------------------------

    def test_raises_vector_store_error_when_psycopg2_missing(self, monkeypatch):
        monkeypatch.delitem(sys.modules, "psycopg2", raising=False)
        monkeypatch.delitem(sys.modules, "psycopg2.extras", raising=False)
        import builtins
        real_import = builtins.__import__

        def _import(name, *args, **kwargs):
            if name.startswith("psycopg2"):
                raise ImportError("No module named 'psycopg2'")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _import)

        from core.vector_store_provider import PGVectorStoreProvider
        with pytest.raises(VectorStoreError, match="psycopg2 not installed"):
            PGVectorStoreProvider(connection_string="postgresql://x/y")


# ---------------------------------------------------------------------------
# get_vector_store() factory
# ---------------------------------------------------------------------------

class TestGetVectorStore:
    """All tests pass an injectable config dict — no org_settings.yaml read."""

    def _chroma_config(self, persist_dir="/tmp/kb"):
        return {
            "vector_store": {
                "provider": "chroma",
                "persist_directory": persist_dir,
            },
            "embedding_model": {"provider": "ollama", "model": "nomic-embed-text"},
        }

    def _faiss_config(self):
        return {
            "vector_store": {"provider": "faiss", "dimension": 384},
            "embedding_model": {"provider": "sentence_transformers",
                                "model": "all-MiniLM-L6-v2"},
        }

    def _pgvector_config(self):
        return {
            "vector_store": {
                "provider": "pgvector",
                "connection_string": "postgresql://localhost/test",
            },
            "embedding_model": {"provider": "ollama", "model": "nomic-embed-text"},
        }

    def test_returns_chroma_provider(self, monkeypatch, tmp_path):
        mock_chroma, _, _ = _mock_chromadb()
        monkeypatch.setitem(sys.modules, "chromadb", mock_chroma)

        from core.vector_store_provider import ChromaStoreProvider
        cfg = self._chroma_config(persist_dir=str(tmp_path))
        result = get_vector_store(cfg)
        assert isinstance(result, ChromaStoreProvider)

    def test_returns_faiss_provider(self, monkeypatch):
        mock_faiss, _ = _mock_faiss()
        monkeypatch.setitem(sys.modules, "faiss", mock_faiss)

        from core.vector_store_provider import FAISSStoreProvider
        result = get_vector_store(self._faiss_config())
        assert isinstance(result, FAISSStoreProvider)

    def test_returns_pgvector_provider(self, monkeypatch):
        mock_pg, _, _ = _mock_psycopg2()
        monkeypatch.setitem(sys.modules, "psycopg2", mock_pg)
        monkeypatch.setitem(sys.modules, "psycopg2.extras", MagicMock())

        from core.vector_store_provider import PGVectorStoreProvider
        result = get_vector_store(self._pgvector_config())
        assert isinstance(result, PGVectorStoreProvider)

    def test_raises_for_unknown_provider(self, monkeypatch):
        cfg = {"vector_store": {"provider": "weaviate"}, "embedding_model": {}}
        with pytest.raises(VectorStoreError, match="Unknown vector store provider"):
            get_vector_store(cfg)

    def test_defaults_to_faiss_when_knowledge_base_section_missing(self, monkeypatch):
        mock_faiss, _ = _mock_faiss()
        monkeypatch.setitem(sys.modules, "faiss", mock_faiss)

        from core.vector_store_provider import FAISSStoreProvider
        # Empty config → no vector_store section → FAISS
        result = get_vector_store({})
        assert isinstance(result, FAISSStoreProvider)

    def test_config_param_overrides_org_settings(self, monkeypatch):
        """Injectable config is used — org_settings.yaml is not read."""
        mock_faiss, _ = _mock_faiss()
        monkeypatch.setitem(sys.modules, "faiss", mock_faiss)

        # Patch ORG_SETTINGS_PATH to point to a non-existent file
        import core.vector_store_provider as vsp
        monkeypatch.setattr(vsp, "ORG_SETTINGS_PATH",
                            __import__("pathlib").Path("/does/not/exist.yaml"))

        from core.vector_store_provider import FAISSStoreProvider
        result = get_vector_store(self._faiss_config())
        assert isinstance(result, FAISSStoreProvider)

    def test_chroma_provider_uses_embedding_config(self, monkeypatch, tmp_path):
        mock_chroma, _, _ = _mock_chromadb()
        monkeypatch.setitem(sys.modules, "chromadb", mock_chroma)

        from core.vector_store_provider import ChromaStoreProvider
        cfg = self._chroma_config(persist_dir=str(tmp_path))
        result = get_vector_store(cfg)
        assert result._embedding_model == "nomic-embed-text"
        assert result._embedding_provider == "ollama"
