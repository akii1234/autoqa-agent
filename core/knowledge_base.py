"""
core/knowledge_base.py
=======================
Orchestrator that connects DocumentProviders to VectorStoreProviders.

All agents that need domain knowledge call KnowledgeBase — never
DocumentProvider or VectorStoreProvider directly.

Configuration is read from org_settings.yaml → knowledge_base section::

    knowledge_base:
      vector_store:
        provider: "chroma"
        persist_directory: ".autoqa_kb"
      embedding_model:
        provider: "ollama"
        model: "nomic-embed-text"
      sources:
        - type: pdf
          path: docs/compliance.pdf
        - type: confluence
          base_url: https://org.atlassian.net
          space_key: RISK
          page_titles: ["AML Policy"]

If the knowledge_base section is absent, self.configured = False and
all query() calls return [] immediately — Agent 5 falls back to YAML rules.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

from config.settings import ORG_SETTINGS_PATH
from core.document_provider import Document, DocumentProvider, DocumentProviderError, get_document_provider
from core.vector_store_provider import RetrievedChunk, VectorStoreProvider, get_vector_store

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _docs_to_retrieved_chunks(docs: list[Document]) -> list[RetrievedChunk]:
    """
    Convert Document list to RetrievedChunk list for indexing.
    relevance_score is set to 0.0 at index time — scores are only
    meaningful at query time, returned by the vector store.
    """
    return [
        RetrievedChunk(
            text=doc.text,
            source_document=doc.source_document,
            relevance_score=0.0,
            metadata={
                **doc.metadata,
                "source_url": doc.source_url,
            },
        )
        for doc in docs
    ]


# ---------------------------------------------------------------------------
# KnowledgeBase
# ---------------------------------------------------------------------------

class KnowledgeBase:
    """
    Orchestrates document loading and vector storage for Agent 5.

    Usage::

        kb = KnowledgeBase()                  # reads org_settings.yaml
        await kb.index_all_sources()          # load + embed + store all docs
        chunks = await kb.query("CTR threshold", top_k=5)
        await kb.index_source({"type": "pdf", "path": "new.pdf"})
    """

    def __init__(
        self,
        org_settings_path: Path | None = None,
        vector_store: VectorStoreProvider | None = None,
    ) -> None:
        """
        Args:
            org_settings_path: injectable for testing (default: config/org_settings.yaml)
            vector_store:      injectable for testing (default: built from org_settings)
        """
        self._org_settings_path: Path = org_settings_path or ORG_SETTINGS_PATH
        self._vector_store: VectorStoreProvider | None = vector_store
        self._sources: list[dict] = []
        self._errors: list[str] = []
        self._kb_config: dict = {}
        self.configured: bool = False

        self._load_config()

    # ------------------------------------------------------------------
    # Config loading
    # ------------------------------------------------------------------

    def _load_config(self) -> None:
        """
        Read org_settings.yaml → knowledge_base section.

        Sets self.configured = True only when the section exists.
        YAML errors are appended to self._errors; configured stays False.
        """
        if not self._org_settings_path.exists():
            return  # no file → not configured, no error

        try:
            data = yaml.safe_load(self._org_settings_path.read_text()) or {}
        except Exception as exc:
            self._errors.append(f"Failed to parse org_settings.yaml: {exc}")
            return

        kb = data.get("knowledge_base")
        if not kb or not isinstance(kb, dict):
            return  # section absent → not configured

        self._kb_config = kb
        self._sources = kb.get("sources") or []
        self.configured = True

    # ------------------------------------------------------------------
    # Vector store access
    # ------------------------------------------------------------------

    def _get_vector_store(self) -> VectorStoreProvider:
        """
        Return injected vector store if provided; otherwise build from config.
        Result is cached — created once, reused for the lifetime of the instance.
        """
        if self._vector_store is None:
            self._vector_store = get_vector_store(self._kb_config)
        return self._vector_store

    # ------------------------------------------------------------------
    # Indexing
    # ------------------------------------------------------------------

    async def index_all_sources(self) -> dict:
        """
        Load all configured sources, embed, and store.

        Returns::

            {
                "sources_processed": int,
                "documents_indexed": int,
                "errors": list[str],
            }

        Errors from any provider are collected, not raised.
        Continues to next source on failure.
        """
        if not self.configured:
            return {"sources_processed": 0, "documents_indexed": 0, "errors": []}

        sources_processed = 0
        documents_indexed = 0
        run_errors: list[str] = []

        for source_config in self._sources:
            result = await self._index_one(source_config)
            sources_processed += result["sources_processed"]
            documents_indexed += result["documents_indexed"]
            run_errors.extend(result["errors"])

        self._errors.extend(run_errors)
        return {
            "sources_processed": sources_processed,
            "documents_indexed": documents_indexed,
            "errors": run_errors,
        }

    async def index_source(self, source_config: dict) -> dict:
        """
        Index a single source at runtime (for ``autoqa knowledge add``).

        Returns the same summary dict as index_all_sources.
        """
        result = await self._index_one(source_config)
        self._errors.extend(result["errors"])
        return result

    async def _index_one(self, source_config: dict) -> dict:
        """Load one source config and index it. Never raises."""
        errors: list[str] = []
        documents_indexed = 0

        try:
            provider: DocumentProvider = get_document_provider(source_config)
        except DocumentProviderError as exc:
            errors.append(f"Provider creation failed: {exc}")
            return {"sources_processed": 0, "documents_indexed": 0, "errors": errors}
        except Exception as exc:
            errors.append(f"Unexpected error creating provider: {exc}")
            return {"sources_processed": 0, "documents_indexed": 0, "errors": errors}

        try:
            docs = await provider.load()
        except Exception as exc:
            errors.append(f"Provider load() failed: {exc}")
            errors.extend(provider.errors)
            return {"sources_processed": 1, "documents_indexed": 0, "errors": errors}

        errors.extend(provider.errors)

        if docs:
            chunks = _docs_to_retrieved_chunks(docs)
            try:
                vs = self._get_vector_store()
                await vs.index(chunks)
                documents_indexed = len(docs)
            except Exception as exc:
                errors.append(f"Vector store indexing failed: {exc}")

        return {
            "sources_processed": 1,
            "documents_indexed": documents_indexed,
            "errors": errors,
        }

    # ------------------------------------------------------------------
    # Querying
    # ------------------------------------------------------------------

    async def query(
        self,
        text: str,
        top_k: int = 5,
        min_score: float = 0.0,
    ) -> list[RetrievedChunk]:
        """
        Query the knowledge base for relevant chunks.

        Returns top_k chunks with relevance_score >= min_score.
        Returns [] (never raises) when not configured or on any error.
        """
        if not self.configured:
            return []

        try:
            vs = self._get_vector_store()
            chunks = await vs.query(text, top_k=top_k)
        except Exception as exc:
            log.error("Knowledge base query failed: %s", exc)
            self._errors.append(f"Query failed: {exc}")
            return []

        if min_score > 0.0:
            chunks = [c for c in chunks if c.relevance_score >= min_score]

        return chunks

    # ------------------------------------------------------------------
    # Deletion
    # ------------------------------------------------------------------

    async def delete_source(self, source_document: str) -> None:
        """Remove all chunks for source_document. Error is logged, not raised."""
        try:
            vs = self._get_vector_store()
            await vs.delete_source(source_document)
        except Exception as exc:
            msg = f"delete_source({source_document!r}) failed: {exc}"
            log.error(msg)
            self._errors.append(msg)

    # ------------------------------------------------------------------
    # Status / health
    # ------------------------------------------------------------------

    async def status(self) -> dict:
        """
        Return current knowledge base status::

            {
                "configured":           bool,
                "chunk_count":          int,
                "sources":              list[dict],
                "vector_store_healthy": bool,
                "errors":               list[str],
            }
        """
        if not self.configured:
            return {
                "configured":           False,
                "chunk_count":          0,
                "sources":              [],
                "vector_store_healthy": False,
                "errors":               self._errors.copy(),
            }

        healthy = await self.health_check()
        try:
            vs = self._get_vector_store()
            count = vs.chunk_count()
        except Exception:
            count = 0

        return {
            "configured":           True,
            "chunk_count":          count,
            "sources":              list(self._sources),
            "vector_store_healthy": healthy,
            "errors":               self._errors.copy(),
        }

    async def health_check(self) -> bool:
        """True if configured and vector store is reachable. Never raises."""
        if not self.configured:
            return False
        try:
            vs = self._get_vector_store()
            return await vs.health_check()
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Errors property
    # ------------------------------------------------------------------

    @property
    def errors(self) -> list[str]:
        return self._errors.copy()


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def get_knowledge_base(
    org_settings_path: Path | None = None,
    vector_store: VectorStoreProvider | None = None,
) -> KnowledgeBase:
    """
    Return a KnowledgeBase instance.

    Both parameters are injectable for testing.
    In production call with no arguments.
    """
    return KnowledgeBase(
        org_settings_path=org_settings_path,
        vector_store=vector_store,
    )
