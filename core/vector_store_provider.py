"""
core/vector_store_provider.py
==============================
Abstract VectorStoreProvider + three concrete implementations.

Providers:
  ChromaStoreProvider   — file-backed ChromaDB (default, zero infrastructure)
  FAISSStoreProvider    — in-memory FAISS (no persistence, good for CI/testing)
  PGVectorStoreProvider — PostgreSQL + pgvector extension

All optional backends are guarded with ImportError so the base package
installs without them. Missing deps produce a clear VectorStoreError message.

Embeddings:
  "ollama"                 → POST {base_url}/api/embeddings  (on-premise)
  "sentence_transformers"  → SentenceTransformer.encode()

Factory:
  get_vector_store(config)  reads org_settings.yaml knowledge_base section.
  Defaults to FAISSStoreProvider when no knowledge_base config is found.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

from config.settings import ORG_SETTINGS_PATH

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

@dataclass
class RetrievedChunk:
    """A single chunk returned from a vector store query."""

    text:             str
    source_document:  str         # e.g. "RBI Master Direction para 14"
    relevance_score:  float       # 0.0 – 1.0
    metadata:         dict = field(default_factory=dict)


class VectorStoreError(Exception):
    """Raised when a vector store operation fails unrecoverably."""


# ---------------------------------------------------------------------------
# Abstract base
# ---------------------------------------------------------------------------

class VectorStoreProvider(ABC):
    """Common interface for all vector store backends."""

    @abstractmethod
    async def index(self, chunks: list[RetrievedChunk]) -> None:
        """Embed and store chunks. Idempotent — re-indexing same doc is safe."""

    @abstractmethod
    async def query(self, text: str, top_k: int = 5) -> list[RetrievedChunk]:
        """Return top_k most relevant chunks for the query text."""

    @abstractmethod
    async def delete_source(self, source_document: str) -> None:
        """Remove all chunks from a specific source document."""

    @abstractmethod
    async def health_check(self) -> bool:
        """Return True if store is reachable and operational."""

    @abstractmethod
    def chunk_count(self) -> int:
        """Return total number of indexed chunks."""


# ---------------------------------------------------------------------------
# Shared embedding helpers
# ---------------------------------------------------------------------------

def _embed_ollama(text: str, model: str, base_url: str) -> list[float]:
    """Call Ollama /api/embeddings and return the embedding vector."""
    try:
        resp = httpx.post(
            f"{base_url.rstrip('/')}/api/embeddings",
            json={"model": model, "prompt": text},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()["embedding"]
    except Exception as exc:
        raise VectorStoreError(f"Ollama embedding failed: {exc}") from exc


def _embed_sentence_transformers(text: str, model_name: str) -> list[float]:
    """Embed using sentence-transformers (on-premise, no Ollama dependency)."""
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        raise VectorStoreError(
            "sentence_transformers not installed. Run: pip install sentence-transformers"
        )
    model = SentenceTransformer(model_name)
    return model.encode(text).tolist()


# ---------------------------------------------------------------------------
# ChromaStoreProvider
# ---------------------------------------------------------------------------

class ChromaStoreProvider(VectorStoreProvider):
    """
    ChromaDB — file-based, no external DB required.
    Default provider for AutoQA.
    """

    def __init__(
        self,
        persist_directory: str | Path,
        collection_name: str = "autoqa_knowledge",
        embedding_model: str = "nomic-embed-text",
        embedding_provider: str = "ollama",
        ollama_base_url: str = "http://localhost:11434",
    ) -> None:
        try:
            import chromadb as _chromadb  # type: ignore
        except ImportError:
            raise VectorStoreError(
                "chromadb not installed. Run: pip install chromadb"
            )

        self._chroma = _chromadb
        self._persist_directory = str(persist_directory)
        self._collection_name = collection_name
        self._embedding_model = embedding_model
        self._embedding_provider = embedding_provider
        self._ollama_base_url = ollama_base_url

        try:
            self._client = _chromadb.PersistentClient(path=self._persist_directory)
            self._collection = self._client.get_or_create_collection(
                name=collection_name
            )
        except Exception as exc:
            raise VectorStoreError(
                f"Failed to initialise ChromaDB at {self._persist_directory!r}: {exc}"
            ) from exc

    # -- Embedding dispatch -----------------------------------------------

    def _embed(self, text: str) -> list[float]:
        if self._embedding_provider == "ollama":
            return _embed_ollama(text, self._embedding_model, self._ollama_base_url)
        return _embed_sentence_transformers(text, self._embedding_model)

    # -- VectorStoreProvider interface ------------------------------------

    async def index(self, chunks: list[RetrievedChunk]) -> None:
        for chunk in chunks:
            try:
                embedding = self._embed(chunk.text)
            except VectorStoreError:
                raise
            except Exception as exc:
                raise VectorStoreError(f"Embedding failed: {exc}") from exc

            chunk_id = f"{chunk.source_document}::{hash(chunk.text)}"
            meta: dict[str, Any] = {
                **chunk.metadata,
                "source_document": chunk.source_document,
                "relevance_score": chunk.relevance_score,
            }
            try:
                self._collection.add(
                    ids=[chunk_id],
                    embeddings=[embedding],
                    documents=[chunk.text],
                    metadatas=[meta],
                )
            except Exception as exc:
                raise VectorStoreError(f"ChromaDB add failed: {exc}") from exc

    async def query(self, text: str, top_k: int = 5) -> list[RetrievedChunk]:
        embedding = self._embed(text)
        count = self._collection.count()
        if count == 0:
            return []
        try:
            results = self._collection.query(
                query_embeddings=[embedding],
                n_results=min(top_k, count),
                include=["documents", "metadatas", "distances"],
            )
        except Exception as exc:
            raise VectorStoreError(f"ChromaDB query failed: {exc}") from exc

        docs  = results.get("documents",  [[]])[0]
        metas = results.get("metadatas",  [[]])[0]
        dists = results.get("distances",  [[]])[0]

        chunks = []
        for doc, meta, dist in zip(docs, metas, dists):
            # Chroma L2 distance → similarity (clamped 0–1)
            score = max(0.0, min(1.0, 1.0 - float(dist)))
            chunks.append(RetrievedChunk(
                text=doc,
                source_document=meta.get("source_document", ""),
                relevance_score=score,
                metadata={k: v for k, v in meta.items()
                          if k not in ("source_document", "relevance_score")},
            ))
        return chunks

    async def delete_source(self, source_document: str) -> None:
        try:
            self._collection.delete(where={"source_document": source_document})
        except Exception as exc:
            raise VectorStoreError(f"ChromaDB delete failed: {exc}") from exc

    async def health_check(self) -> bool:
        try:
            self._client.list_collections()
            return True
        except Exception:
            return False

    def chunk_count(self) -> int:
        try:
            return self._collection.count()
        except Exception:
            return 0


# ---------------------------------------------------------------------------
# FAISSStoreProvider
# ---------------------------------------------------------------------------

class FAISSStoreProvider(VectorStoreProvider):
    """
    FAISS — in-memory, no persistence between runs.
    Zero infrastructure. Good for testing and small codebases.
    Uses sentence-transformers for embeddings.
    """

    def __init__(
        self,
        embedding_model: str = "all-MiniLM-L6-v2",
        dimension: int = 384,
    ) -> None:
        try:
            import faiss as _faiss  # type: ignore
        except ImportError:
            raise VectorStoreError(
                "faiss-cpu not installed. Run: pip install faiss-cpu"
            )
        try:
            import numpy as _np
        except ImportError:
            raise VectorStoreError(
                "numpy not installed. Run: pip install numpy"
            )

        self._faiss = _faiss
        self._np = _np
        self._embedding_model = embedding_model
        self._dimension = dimension
        self._index = _faiss.IndexFlatIP(dimension)
        self._chunks: list[RetrievedChunk] = []
        self._st_model: Any = None  # lazy-loaded SentenceTransformer

    def _get_st_model(self) -> Any:
        if self._st_model is None:
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError:
                raise VectorStoreError(
                    "sentence_transformers not installed. Run: pip install sentence-transformers"
                )
            self._st_model = SentenceTransformer(self._embedding_model)
        return self._st_model

    def _embed(self, text: str):  # returns numpy float32 array shape (1, dim)
        model = self._get_st_model()
        vec = model.encode(text)
        return self._np.array([vec], dtype=self._np.float32)

    async def index(self, chunks: list[RetrievedChunk]) -> None:
        for chunk in chunks:
            vec = self._embed(chunk.text)
            self._faiss.normalize_L2(vec)
            self._index.add(vec)
            self._chunks.append(chunk)

    async def query(self, text: str, top_k: int = 5) -> list[RetrievedChunk]:
        if not self._chunks:
            return []
        query_vec = self._embed(text)
        self._faiss.normalize_L2(query_vec)
        k = min(top_k, len(self._chunks))
        scores, indices = self._index.search(query_vec, k)

        results: list[RetrievedChunk] = []
        for score, idx in zip(scores[0], indices[0]):
            if idx < 0 or idx >= len(self._chunks):
                continue
            c = self._chunks[idx]
            results.append(RetrievedChunk(
                text=c.text,
                source_document=c.source_document,
                relevance_score=float(score),
                metadata=c.metadata,
            ))
        return results

    async def delete_source(self, source_document: str) -> None:
        remaining = [c for c in self._chunks if c.source_document != source_document]
        # Rebuild index from scratch
        self._index = self._faiss.IndexFlatIP(self._dimension)
        self._chunks = []
        for chunk in remaining:
            vec = self._embed(chunk.text)
            self._faiss.normalize_L2(vec)
            self._index.add(vec)
            self._chunks.append(chunk)

    async def health_check(self) -> bool:
        return True  # always available — in-memory

    def chunk_count(self) -> int:
        return len(self._chunks)


# ---------------------------------------------------------------------------
# PGVectorStoreProvider
# ---------------------------------------------------------------------------

class PGVectorStoreProvider(VectorStoreProvider):
    """
    PostgreSQL + pgvector extension.
    For teams already running Postgres.
    """

    def __init__(
        self,
        connection_string: str,
        table_name: str = "autoqa_chunks",
        embedding_model: str = "nomic-embed-text",
        embedding_provider: str = "ollama",
        ollama_base_url: str = "http://localhost:11434",
    ) -> None:
        try:
            import psycopg2 as _psycopg2  # type: ignore
        except ImportError:
            raise VectorStoreError(
                "psycopg2 not installed. Run: pip install psycopg2-binary"
            )

        self._psycopg2 = _psycopg2
        self._connection_string = connection_string
        self._table_name = table_name
        self._embedding_model = embedding_model
        self._embedding_provider = embedding_provider
        self._ollama_base_url = ollama_base_url
        self._dimension: int | None = None
        self._schema_created = False

    def _connect(self):
        try:
            return self._psycopg2.connect(self._connection_string)
        except Exception as exc:
            raise VectorStoreError(f"DB connection failed: {exc}") from exc

    def _embed(self, text: str) -> list[float]:
        if self._embedding_provider == "ollama":
            return _embed_ollama(text, self._embedding_model, self._ollama_base_url)
        return _embed_sentence_transformers(text, self._embedding_model)

    def _ensure_schema(self, conn, dimension: int) -> None:
        with conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS {self._table_name} (
                    id SERIAL PRIMARY KEY,
                    text TEXT NOT NULL,
                    source_document TEXT NOT NULL,
                    relevance_score FLOAT DEFAULT 0,
                    metadata JSONB DEFAULT '{{}}',
                    embedding vector({dimension})
                );
            """)
            cur.execute(f"""
                CREATE INDEX IF NOT EXISTS {self._table_name}_embedding_idx
                    ON {self._table_name} USING ivfflat (embedding vector_cosine_ops);
            """)
        conn.commit()

    async def index(self, chunks: list[RetrievedChunk]) -> None:
        import json
        conn = self._connect()
        try:
            for chunk in chunks:
                embedding = self._embed(chunk.text)
                if not self._schema_created:
                    self._dimension = len(embedding)
                    self._ensure_schema(conn, self._dimension)
                    self._schema_created = True
                with conn.cursor() as cur:
                    cur.execute(
                        f"INSERT INTO {self._table_name} "
                        f"(text, source_document, relevance_score, metadata, embedding) "
                        f"VALUES (%s, %s, %s, %s, %s)",
                        (
                            chunk.text,
                            chunk.source_document,
                            chunk.relevance_score,
                            json.dumps(chunk.metadata),
                            embedding,
                        ),
                    )
            conn.commit()
        finally:
            conn.close()

    async def query(self, text: str, top_k: int = 5) -> list[RetrievedChunk]:
        import json
        embedding = self._embed(text)
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT text, source_document, relevance_score, metadata, "
                    f"1 - (embedding <=> %s::vector) AS similarity "
                    f"FROM {self._table_name} "
                    f"ORDER BY embedding <=> %s::vector "
                    f"LIMIT %s",
                    (embedding, embedding, top_k),
                )
                rows = cur.fetchall()
        finally:
            conn.close()

        return [
            RetrievedChunk(
                text=row[0],
                source_document=row[1],
                relevance_score=float(row[4]),
                metadata=row[3] if isinstance(row[3], dict)
                         else json.loads(row[3] or "{}"),
            )
            for row in rows
        ]

    async def delete_source(self, source_document: str) -> None:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"DELETE FROM {self._table_name} WHERE source_document = %s",
                    (source_document,),
                )
            conn.commit()
        finally:
            conn.close()

    async def health_check(self) -> bool:
        try:
            conn = self._connect()
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            conn.close()
            return True
        except Exception:
            return False

    def chunk_count(self) -> int:
        try:
            conn = self._connect()
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) FROM {self._table_name}")
                count = cur.fetchone()[0]
            conn.close()
            return int(count)
        except Exception:
            return 0


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def get_vector_store(config: dict | None = None) -> VectorStoreProvider:
    """
    Return a configured VectorStoreProvider.

    Args:
        config: Injectable dict matching the ``knowledge_base`` section of
                org_settings.yaml. When None, reads from org_settings.yaml.
                Defaults to FAISSStoreProvider if ``knowledge_base`` section
                is absent.

    Expected shape::

        knowledge_base:
          vector_store:
            provider: "chroma"           # chroma | faiss | pgvector
            persist_directory: ".autoqa_kb"
            connection_string: "..."     # pgvector only
          embedding_model:
            provider: "ollama"           # ollama | sentence_transformers
            model: "nomic-embed-text"
    """
    if config is None:
        try:
            data = yaml.safe_load(ORG_SETTINGS_PATH.read_text()) or {}
        except Exception:
            data = {}
        config = data.get("knowledge_base") or {}

    vs_cfg  = config.get("vector_store")  or {}
    emb_cfg = config.get("embedding_model") or {}

    # If no vector_store config at all, default to FAISS (zero infrastructure)
    if not vs_cfg:
        return FAISSStoreProvider()

    provider         = vs_cfg.get("provider", "faiss").lower()
    emb_provider     = emb_cfg.get("provider", "sentence_transformers")
    emb_model        = emb_cfg.get("model", "all-MiniLM-L6-v2")
    ollama_base_url  = emb_cfg.get("ollama_base_url", "http://localhost:11434")

    if provider == "chroma":
        persist_dir = vs_cfg.get("persist_directory", ".autoqa_kb")
        return ChromaStoreProvider(
            persist_directory=persist_dir,
            collection_name=vs_cfg.get("collection_name", "autoqa_knowledge"),
            embedding_model=emb_model,
            embedding_provider=emb_provider,
            ollama_base_url=ollama_base_url,
        )

    if provider == "faiss":
        return FAISSStoreProvider(
            embedding_model=emb_model,
            dimension=vs_cfg.get("dimension", 384),
        )

    if provider == "pgvector":
        conn_str = vs_cfg.get("connection_string", "")
        return PGVectorStoreProvider(
            connection_string=conn_str,
            table_name=vs_cfg.get("table_name", "autoqa_chunks"),
            embedding_model=emb_model,
            embedding_provider=emb_provider,
            ollama_base_url=ollama_base_url,
        )

    raise VectorStoreError(
        f"Unknown vector store provider: {provider!r}. "
        "Expected one of: chroma, faiss, pgvector"
    )
