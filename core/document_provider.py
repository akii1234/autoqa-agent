"""
core/document_provider.py
==========================
Abstract DocumentProvider + five concrete implementations.

Providers:
  PDFDocumentProvider        — local PDF files via pypdf
  TextDocumentProvider       — local .txt / .md / .rst files (stdlib only)
  ConfluenceDocumentProvider — Confluence REST API v1 (Bearer PAT)
  URLDocumentProvider        — arbitrary HTTP URLs via httpx
  WordDocumentProvider       — local .docx files via python-docx

All providers:
  - Never raise from load() except ConfluenceDocumentProvider on 401
  - Accumulate non-fatal errors in self._errors
  - Are async: load() and health_check() are coroutines

Chunking:
  _chunk_text() — word-count-based overlapping windows
  minimum chunk size = min(10, chunk_size) words

Factory:
  get_document_provider(source_config) — reads a config dict as in org_settings.yaml
"""

from __future__ import annotations

import html
import logging
import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

@dataclass
class Document:
    """A single chunk of text from a source document."""

    text:             str
    source_document:  str         # human-readable: "RBI Master Direction para 14"
    source_url:       str | None = None
    metadata:         dict = field(default_factory=dict)
    # Common metadata keys:
    #   page:        int   — PDF page number
    #   section:     str   — heading or section title
    #   chunk_index: int   — position within source
    #   word_count:  int


class DocumentProviderError(Exception):
    """Raised when a provider cannot load or access its source."""


# ---------------------------------------------------------------------------
# Chunking helper
# ---------------------------------------------------------------------------

def _chunk_text(
    text: str,
    chunk_size: int = 500,
    chunk_overlap: int = 50,
) -> list[str]:
    """
    Split *text* into overlapping chunks by approximate word count.

    Args:
        text:          Input text to split.
        chunk_size:    Target words per chunk.
        chunk_overlap: Words repeated at start of next chunk.

    Returns:
        List of text strings. Each chunk has at least
        ``min(10, chunk_size)`` words; shorter trailing fragments are dropped.
    """
    words = text.split()
    if not words:
        return []

    min_words = min(10, chunk_size)
    step = max(1, chunk_size - chunk_overlap)
    chunks: list[str] = []
    start = 0

    while start < len(words):
        end = min(start + chunk_size, len(words))
        chunk_words = words[start:end]
        if len(chunk_words) >= min_words:
            chunks.append(" ".join(chunk_words))
        start += step

    return chunks


# ---------------------------------------------------------------------------
# HTML stripping (used by Confluence and URL providers)
# ---------------------------------------------------------------------------

def _strip_html(raw: str) -> str:
    """Remove HTML tags and decode entities. Uses regex — no external deps."""
    # Remove <script> and <style> blocks including their content
    text = re.sub(
        r"<(script|style)[^>]*>.*?</(script|style)>",
        " ",
        raw,
        flags=re.DOTALL | re.IGNORECASE,
    )
    # Remove all remaining tags
    text = re.sub(r"<[^>]+>", " ", text)
    # Unescape common HTML entities
    text = html.unescape(text)
    # Collapse whitespace
    text = re.sub(r"\s+", " ", text).strip()
    return text


# ---------------------------------------------------------------------------
# Abstract base
# ---------------------------------------------------------------------------

class DocumentProvider(ABC):
    """Common async interface for all document source backends."""

    def __init__(self) -> None:
        self._errors: list[str] = []

    @abstractmethod
    async def load(self) -> list[Document]:
        """
        Load source, split into chunks, return Document list.
        Never raises (except ConfluenceDocumentProvider on 401).
        Non-fatal errors are appended to self._errors.
        """

    @abstractmethod
    async def health_check(self) -> bool:
        """Return True if source is reachable. Never raises."""

    @property
    def errors(self) -> list[str]:
        """Non-fatal errors encountered during load()."""
        return list(self._errors)


# ---------------------------------------------------------------------------
# PDFDocumentProvider
# ---------------------------------------------------------------------------

class PDFDocumentProvider(DocumentProvider):
    """Loads PDF files from a local path (single file or directory)."""

    def __init__(
        self,
        path: str | Path,
        glob: str = "*.pdf",
        chunk_size: int = 500,
        chunk_overlap: int = 50,
    ) -> None:
        super().__init__()
        self._path = Path(path)
        self._glob = glob
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap

    def _pdf_files(self) -> list[Path]:
        if self._path.is_file():
            return [self._path]
        if self._path.is_dir():
            return sorted(self._path.glob(self._glob))
        return []

    async def load(self) -> list[Document]:
        try:
            import pypdf  # type: ignore
            PdfReadError = pypdf.errors.PdfReadError
        except ImportError:
            raise DocumentProviderError(
                "pypdf not installed. Run: pip install 'autoqa-agent[rag]'"
            )

        documents: list[Document] = []

        for pdf_path in self._pdf_files():
            try:
                reader = pypdf.PdfReader(str(pdf_path))
            except Exception as exc:
                self._errors.append(f"Failed to open {pdf_path.name}: {exc}")
                continue

            for page_num, page in enumerate(reader.pages, start=1):
                try:
                    page_text = page.extract_text() or ""
                except Exception as exc:
                    self._errors.append(
                        f"{pdf_path.name} p.{page_num}: extract failed — {exc}"
                    )
                    continue

                source_doc = f"{pdf_path.name} p.{page_num}"
                source_url = str(pdf_path.resolve())

                for idx, chunk in enumerate(
                    _chunk_text(page_text, self._chunk_size, self._chunk_overlap)
                ):
                    documents.append(Document(
                        text=chunk,
                        source_document=source_doc,
                        source_url=source_url,
                        metadata={
                            "page":        page_num,
                            "chunk_index": idx,
                            "word_count":  len(chunk.split()),
                        },
                    ))

        return documents

    async def health_check(self) -> bool:
        try:
            return bool(self._pdf_files())
        except Exception:
            return False


# ---------------------------------------------------------------------------
# TextDocumentProvider
# ---------------------------------------------------------------------------

class TextDocumentProvider(DocumentProvider):
    """Loads plain text files (.txt, .md, .rst) from a local path. No external deps."""

    def __init__(
        self,
        path: str | Path,
        glob: str = "*.txt",
        encoding: str = "utf-8",
        chunk_size: int = 500,
        chunk_overlap: int = 50,
    ) -> None:
        super().__init__()
        self._path = Path(path)
        self._glob = glob
        self._encoding = encoding
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap

    def _text_files(self) -> list[Path]:
        if self._path.is_file():
            return [self._path]
        if self._path.is_dir():
            return sorted(self._path.glob(self._glob))
        return []

    async def load(self) -> list[Document]:
        documents: list[Document] = []

        for file_path in self._text_files():
            # Try configured encoding, then latin-1 fallback
            text: str | None = None
            try:
                text = file_path.read_text(encoding=self._encoding)
            except UnicodeDecodeError:
                try:
                    text = file_path.read_text(encoding="latin-1")
                except Exception as exc:
                    self._errors.append(
                        f"Failed to decode {file_path.name}: {exc}"
                    )
                    continue
            except Exception as exc:
                self._errors.append(f"Failed to read {file_path.name}: {exc}")
                continue

            source_url = str(file_path.resolve())

            for idx, chunk in enumerate(
                _chunk_text(text, self._chunk_size, self._chunk_overlap)
            ):
                documents.append(Document(
                    text=chunk,
                    source_document=file_path.name,
                    source_url=source_url,
                    metadata={
                        "chunk_index": idx,
                        "word_count":  len(chunk.split()),
                    },
                ))

        return documents

    async def health_check(self) -> bool:
        try:
            return bool(self._text_files())
        except Exception:
            return False


# ---------------------------------------------------------------------------
# ConfluenceDocumentProvider
# ---------------------------------------------------------------------------

class ConfluenceDocumentProvider(DocumentProvider):
    """
    Loads pages from a Confluence space via REST API v1.
    Auth: PAT token via Bearer header.
    """

    def __init__(
        self,
        base_url: str,
        space_key: str,
        page_titles: list[str] | None = None,
        pat: str | None = None,
        chunk_size: int = 500,
        chunk_overlap: int = 50,
    ) -> None:
        super().__init__()
        self._base_url = base_url.rstrip("/")
        self._space_key = space_key
        self._page_titles = page_titles
        self._pat = pat or os.environ.get("CONFLUENCE_PAT", "")
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._pat}"}

    def _api_url(self, path: str) -> str:
        return f"{self._base_url}/wiki/rest/api/{path.lstrip('/')}"

    async def _fetch_pages(self, client: httpx.AsyncClient) -> list[dict]:
        """Return raw page dicts from Confluence API."""
        if self._page_titles:
            pages: list[dict] = []
            for title in self._page_titles:
                resp = await client.get(
                    self._api_url("content"),
                    params={
                        "spaceKey": self._space_key,
                        "title":    title,
                        "expand":   "body.storage",
                    },
                    headers=self._headers(),
                )
                if resp.status_code == 401:
                    raise DocumentProviderError(
                        "Confluence auth failed — check CONFLUENCE_PAT"
                    )
                if resp.status_code == 404:
                    self._errors.append(f"Page not found: {title!r}")
                    continue
                if resp.status_code >= 400:
                    self._errors.append(
                        f"HTTP {resp.status_code} fetching {title!r}"
                    )
                    continue
                data = resp.json()
                pages.extend(data.get("results") or [])
            return pages
        else:
            # Load all pages in space
            resp = await client.get(
                self._api_url("content"),
                params={
                    "spaceKey": self._space_key,
                    "expand":   "body.storage",
                    "limit":    200,
                },
                headers=self._headers(),
            )
            if resp.status_code == 401:
                raise DocumentProviderError(
                    "Confluence auth failed — check CONFLUENCE_PAT"
                )
            if resp.status_code >= 400:
                self._errors.append(
                    f"HTTP {resp.status_code} fetching space {self._space_key!r}"
                )
                return []
            return resp.json().get("results") or []

    async def load(self) -> list[Document]:
        documents: list[Document] = []

        async with httpx.AsyncClient(timeout=30) as client:
            pages = await self._fetch_pages(client)

        for page in pages:
            page_id    = page.get("id", "")
            page_title = page.get("title", "untitled")
            body_html  = (
                page.get("body", {})
                    .get("storage", {})
                    .get("value", "")
            )
            plain_text = _strip_html(body_html)
            source_doc = f"{self._space_key}/{page_title}"
            source_url = (
                f"{self._base_url}/wiki/spaces/{self._space_key}"
                f"/pages/{page_id}"
            )

            for idx, chunk in enumerate(
                _chunk_text(plain_text, self._chunk_size, self._chunk_overlap)
            ):
                documents.append(Document(
                    text=chunk,
                    source_document=source_doc,
                    source_url=source_url,
                    metadata={
                        "space":       self._space_key,
                        "page_title":  page_title,
                        "page_id":     page_id,
                        "chunk_index": idx,
                        "word_count":  len(chunk.split()),
                    },
                ))

        return documents

    async def health_check(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(
                    self._api_url(f"space/{self._space_key}"),
                    headers=self._headers(),
                )
                return resp.status_code == 200
        except Exception:
            return False


# ---------------------------------------------------------------------------
# URLDocumentProvider
# ---------------------------------------------------------------------------

class URLDocumentProvider(DocumentProvider):
    """Loads content from a list of HTTP URLs. Strips HTML to extract plain text."""

    def __init__(
        self,
        urls: list[str],
        chunk_size: int = 500,
        chunk_overlap: int = 50,
        timeout: int = 30,
    ) -> None:
        super().__init__()
        self._urls = list(urls)
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap
        self._timeout = timeout

    async def load(self) -> list[Document]:
        documents: list[Document] = []
        fetched_at = datetime.now(timezone.utc).isoformat()

        async with httpx.AsyncClient(
            timeout=self._timeout, follow_redirects=True
        ) as client:
            for url in self._urls:
                try:
                    resp = await client.get(url)
                    resp.raise_for_status()
                except httpx.TimeoutException:
                    self._errors.append(f"Timeout fetching {url}")
                    continue
                except httpx.HTTPStatusError as exc:
                    self._errors.append(
                        f"HTTP {exc.response.status_code} fetching {url}"
                    )
                    continue
                except Exception as exc:
                    self._errors.append(f"Error fetching {url}: {exc}")
                    continue

                plain_text = _strip_html(resp.text)
                parsed     = urlparse(url)
                source_doc = f"{parsed.netloc}{parsed.path}"

                for idx, chunk in enumerate(
                    _chunk_text(plain_text, self._chunk_size, self._chunk_overlap)
                ):
                    documents.append(Document(
                        text=chunk,
                        source_document=source_doc,
                        source_url=url,
                        metadata={
                            "url":         url,
                            "fetched_at":  fetched_at,
                            "chunk_index": idx,
                            "word_count":  len(chunk.split()),
                        },
                    ))

        return documents

    async def health_check(self) -> bool:
        if not self._urls:
            return False
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.head(self._urls[0], follow_redirects=True)
                return resp.status_code < 400
        except Exception:
            return False


# ---------------------------------------------------------------------------
# WordDocumentProvider
# ---------------------------------------------------------------------------

class WordDocumentProvider(DocumentProvider):
    """Loads .docx files from a local path. Uses python-docx."""

    def __init__(
        self,
        path: str | Path,
        glob: str = "*.docx",
        chunk_size: int = 500,
        chunk_overlap: int = 50,
    ) -> None:
        super().__init__()
        self._path = Path(path)
        self._glob = glob
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap

    def _docx_files(self) -> list[Path]:
        if self._path.is_file():
            return [self._path]
        if self._path.is_dir():
            return sorted(self._path.glob(self._glob))
        return []

    async def load(self) -> list[Document]:
        try:
            import docx as _docx  # type: ignore
        except ImportError:
            raise DocumentProviderError(
                "python-docx not installed. Run: pip install 'autoqa-agent[rag]'"
            )

        documents: list[Document] = []

        for docx_path in self._docx_files():
            try:
                doc = _docx.Document(str(docx_path))
                full_text = "\n".join(
                    p.text for p in doc.paragraphs if p.text.strip()
                )
            except Exception as exc:
                self._errors.append(f"Failed to read {docx_path.name}: {exc}")
                continue

            source_url = str(docx_path.resolve())

            for idx, chunk in enumerate(
                _chunk_text(full_text, self._chunk_size, self._chunk_overlap)
            ):
                documents.append(Document(
                    text=chunk,
                    source_document=docx_path.name,
                    source_url=source_url,
                    metadata={
                        "chunk_index": idx,
                        "word_count":  len(chunk.split()),
                    },
                ))

        return documents

    async def health_check(self) -> bool:
        try:
            return bool(self._docx_files())
        except Exception:
            return False


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def get_document_provider(source_config: dict) -> DocumentProvider:
    """
    Create a DocumentProvider from a source config dict.

    Config shapes (matching org_settings.yaml sources list entries)::

        { "type": "pdf",  "path": "docs/", "glob": "*.pdf" }
        { "type": "text", "path": "docs/", "glob": "*.txt" }
        { "type": "confluence", "base_url": "...", "space_key": "RISK",
          "page_titles": ["AML Policy"] }
        { "type": "url",  "urls": ["https://..."] }
        { "type": "word", "path": "docs/", "glob": "*.docx" }

    Raises:
        DocumentProviderError: unknown type or missing required field.
    """
    src_type = source_config.get("type", "").lower()

    if src_type == "pdf":
        path = source_config.get("path")
        if not path:
            raise DocumentProviderError("pdf source requires 'path'")
        return PDFDocumentProvider(
            path=path,
            glob=source_config.get("glob", "*.pdf"),
            chunk_size=source_config.get("chunk_size", 500),
            chunk_overlap=source_config.get("chunk_overlap", 50),
        )

    if src_type == "text":
        path = source_config.get("path")
        if not path:
            raise DocumentProviderError("text source requires 'path'")
        return TextDocumentProvider(
            path=path,
            glob=source_config.get("glob", "*.txt"),
            encoding=source_config.get("encoding", "utf-8"),
            chunk_size=source_config.get("chunk_size", 500),
            chunk_overlap=source_config.get("chunk_overlap", 50),
        )

    if src_type == "confluence":
        base_url  = source_config.get("base_url")
        space_key = source_config.get("space_key")
        if not base_url:
            raise DocumentProviderError("confluence source requires 'base_url'")
        if not space_key:
            raise DocumentProviderError("confluence source requires 'space_key'")
        return ConfluenceDocumentProvider(
            base_url=base_url,
            space_key=space_key,
            page_titles=source_config.get("page_titles"),
            pat=source_config.get("pat"),
            chunk_size=source_config.get("chunk_size", 500),
            chunk_overlap=source_config.get("chunk_overlap", 50),
        )

    if src_type == "url":
        urls = source_config.get("urls")
        if not urls:
            raise DocumentProviderError("url source requires 'urls' list")
        return URLDocumentProvider(
            urls=urls,
            chunk_size=source_config.get("chunk_size", 500),
            chunk_overlap=source_config.get("chunk_overlap", 50),
            timeout=source_config.get("timeout", 30),
        )

    if src_type == "word":
        path = source_config.get("path")
        if not path:
            raise DocumentProviderError("word source requires 'path'")
        return WordDocumentProvider(
            path=path,
            glob=source_config.get("glob", "*.docx"),
            chunk_size=source_config.get("chunk_size", 500),
            chunk_overlap=source_config.get("chunk_overlap", 50),
        )

    if not src_type:
        raise DocumentProviderError("source config missing 'type' field")

    raise DocumentProviderError(f"Unknown source type: {src_type!r}")
