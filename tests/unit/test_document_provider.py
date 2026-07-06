"""
tests/unit/test_document_provider.py
======================================
Unit tests for core/document_provider.py

All external dependencies are mocked — no real HTTP calls, no real pypdf,
no filesystem reads outside tmp_path.
"""

from __future__ import annotations

import builtins
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch, call

import pytest

from core.document_provider import (
    Document,
    DocumentProvider,
    DocumentProviderError,
    _chunk_text,
    _strip_html,
    get_document_provider,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _words(n: int) -> str:
    """Return a string of n distinct words."""
    return " ".join(f"word{i}" for i in range(n))


def _mock_async_client(status: int = 200, json_data: dict | None = None,
                       text: str = "", raise_on_get=None, raise_on_head=None):
    """Return a mock httpx.AsyncClient context manager."""
    mock_resp = MagicMock()
    mock_resp.status_code = status
    mock_resp.json.return_value = json_data or {}
    mock_resp.text = text
    if status >= 400:
        import httpx
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"HTTP {status}", request=MagicMock(), response=mock_resp
        )
    else:
        mock_resp.raise_for_status.return_value = None

    mock_client = AsyncMock()
    if raise_on_get:
        mock_client.get.side_effect = raise_on_get
    else:
        mock_client.get.return_value = mock_resp
    if raise_on_head:
        mock_client.head.side_effect = raise_on_head
    else:
        mock_client.head.return_value = mock_resp

    ctx = AsyncMock()
    ctx.__aenter__ = AsyncMock(return_value=mock_client)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return ctx, mock_client, mock_resp


def _mock_pypdf(pages_text: list[str], raise_on_open=None):
    """Build a mock pypdf module with configurable pages."""
    mock_page_objs = []
    for t in pages_text:
        pg = MagicMock()
        pg.extract_text.return_value = t
        mock_page_objs.append(pg)

    mock_reader = MagicMock()
    mock_reader.pages = mock_page_objs

    mock_errors = MagicMock()
    mock_errors.PdfReadError = RuntimeError  # reuse RuntimeError as stand-in

    mock_pypdf = MagicMock()
    if raise_on_open:
        mock_pypdf.PdfReader.side_effect = raise_on_open
    else:
        mock_pypdf.PdfReader.return_value = mock_reader
    mock_pypdf.errors = mock_errors

    return mock_pypdf, mock_reader


# ============================================================
# _chunk_text
# ============================================================

class TestChunkText:
    def test_short_text_returns_one_chunk(self):
        text = _words(20)
        chunks = _chunk_text(text, chunk_size=500)
        assert len(chunks) == 1
        assert chunks[0] == text

    def test_long_text_returns_multiple_chunks(self):
        text = _words(1200)
        chunks = _chunk_text(text, chunk_size=500, chunk_overlap=50)
        assert len(chunks) > 1

    def test_overlap_words_appear_in_consecutive_chunks(self):
        # chunk_size=10, overlap=3 → step=7
        text = _words(25)
        chunks = _chunk_text(text, chunk_size=10, chunk_overlap=3)
        assert len(chunks) >= 2
        tail_words = set(chunks[0].split()[-3:])
        head_words = set(chunks[1].split()[:3])
        assert tail_words == head_words

    def test_empty_string_returns_empty_list(self):
        assert _chunk_text("") == []

    def test_fewer_than_10_words_skipped_with_default_chunk_size(self):
        # 7 words, default chunk_size=500, min_words=10 → skip
        text = _words(7)
        assert _chunk_text(text, chunk_size=500) == []

    def test_small_chunk_size_respects_min(self):
        # chunk_size=5 → min_words=5; text of 20 words → chunks of 5 words
        text = _words(20)
        chunks = _chunk_text(text, chunk_size=5, chunk_overlap=2)
        assert len(chunks) > 0
        for chunk in chunks:
            assert len(chunk.split()) >= 5

    def test_chunk_size_5_overlap_2_exact_word_counts(self):
        # 14 words, chunk_size=5, overlap=2 → step=3
        # chunk 0: words 0-4  (5 words)
        # chunk 1: words 3-7  (5 words)
        # chunk 2: words 6-10 (5 words)
        # chunk 3: words 9-13 (5 words)
        text = _words(14)
        chunks = _chunk_text(text, chunk_size=5, chunk_overlap=2)
        for chunk in chunks:
            assert len(chunk.split()) == 5

    def test_whitespace_only_returns_empty(self):
        assert _chunk_text("   \n\t  ") == []

    def test_exact_chunk_size_words_is_one_chunk(self):
        text = _words(500)
        chunks = _chunk_text(text, chunk_size=500, chunk_overlap=0)
        assert len(chunks) == 1


# ============================================================
# Document dataclass
# ============================================================

class TestDocument:
    def test_all_fields_populate_correctly(self):
        doc = Document(
            text="hello world",
            source_document="RBI para 14",
            source_url="https://rbi.org/doc",
            metadata={"page": 3},
        )
        assert doc.text == "hello world"
        assert doc.source_document == "RBI para 14"
        assert doc.source_url == "https://rbi.org/doc"
        assert doc.metadata == {"page": 3}

    def test_metadata_defaults_to_empty_dict(self):
        doc = Document(text="x", source_document="doc")
        assert doc.metadata == {}

    def test_source_url_defaults_to_none(self):
        doc = Document(text="x", source_document="doc")
        assert doc.source_url is None


# ============================================================
# PDFDocumentProvider
# ============================================================

class TestPDFDocumentProvider:
    def _make(self, monkeypatch, tmp_path, page_texts, glob="*.pdf",
               raise_on_open=None):
        mock_pdf, _ = _mock_pypdf(page_texts, raise_on_open)
        monkeypatch.setitem(sys.modules, "pypdf", mock_pdf)

        from core.document_provider import PDFDocumentProvider
        # Create a dummy pdf file so health_check / file discovery works
        pdf_file = tmp_path / "test.pdf"
        pdf_file.write_bytes(b"%PDF-1.4")
        return PDFDocumentProvider(pdf_file, chunk_size=20, chunk_overlap=2), pdf_file

    @pytest.mark.asyncio
    async def test_single_pdf_returns_documents(self, monkeypatch, tmp_path):
        provider, _ = self._make(monkeypatch, tmp_path, [_words(30)])
        docs = await provider.load()
        assert len(docs) >= 1

    @pytest.mark.asyncio
    async def test_source_document_contains_filename_and_page(self, monkeypatch, tmp_path):
        provider, pdf_file = self._make(monkeypatch, tmp_path, [_words(30)])
        docs = await provider.load()
        assert docs[0].source_document == f"{pdf_file.name} p.1"

    @pytest.mark.asyncio
    async def test_source_url_is_absolute_path(self, monkeypatch, tmp_path):
        provider, pdf_file = self._make(monkeypatch, tmp_path, [_words(30)])
        docs = await provider.load()
        assert docs[0].source_url == str(pdf_file.resolve())

    @pytest.mark.asyncio
    async def test_metadata_contains_page_number(self, monkeypatch, tmp_path):
        provider, _ = self._make(monkeypatch, tmp_path, [_words(30)])
        docs = await provider.load()
        assert docs[0].metadata["page"] == 1

    @pytest.mark.asyncio
    async def test_metadata_contains_chunk_index(self, monkeypatch, tmp_path):
        provider, _ = self._make(monkeypatch, tmp_path, [_words(30)])
        docs = await provider.load()
        assert "chunk_index" in docs[0].metadata

    @pytest.mark.asyncio
    async def test_long_page_splits_into_multiple_chunks(self, monkeypatch, tmp_path):
        # chunk_size=20, text 100 words → multiple chunks
        provider, _ = self._make(monkeypatch, tmp_path, [_words(100)])
        docs = await provider.load()
        assert len(docs) > 1

    @pytest.mark.asyncio
    async def test_directory_with_two_pdfs_loads_both(self, monkeypatch, tmp_path):
        mock_pdf, _ = _mock_pypdf([_words(30)])
        monkeypatch.setitem(sys.modules, "pypdf", mock_pdf)

        (tmp_path / "a.pdf").write_bytes(b"%PDF")
        (tmp_path / "b.pdf").write_bytes(b"%PDF")

        from core.document_provider import PDFDocumentProvider
        provider = PDFDocumentProvider(tmp_path, chunk_size=20, chunk_overlap=2)
        docs = await provider.load()
        # Two files, each one page with 30 words → 2 files × chunks
        filenames = {d.source_document.split(" p.")[0] for d in docs}
        assert len(filenames) == 2

    @pytest.mark.asyncio
    async def test_corrupted_pdf_appended_to_errors(self, monkeypatch, tmp_path):
        # PdfReadError on open → error appended, returns []
        mock_pdf, _ = _mock_pypdf([], raise_on_open=RuntimeError("corrupted"))
        mock_pdf.errors.PdfReadError = RuntimeError
        monkeypatch.setitem(sys.modules, "pypdf", mock_pdf)

        pdf_file = tmp_path / "bad.pdf"
        pdf_file.write_bytes(b"not a pdf")

        from core.document_provider import PDFDocumentProvider
        provider = PDFDocumentProvider(pdf_file)
        docs = await provider.load()
        assert docs == []
        assert len(provider.errors) == 1

    @pytest.mark.asyncio
    async def test_health_check_false_when_no_path(self, monkeypatch, tmp_path):
        monkeypatch.setitem(sys.modules, "pypdf", MagicMock())
        from core.document_provider import PDFDocumentProvider
        provider = PDFDocumentProvider(tmp_path / "missing.pdf")
        assert await provider.health_check() is False

    @pytest.mark.asyncio
    async def test_health_check_true_when_pdf_exists(self, monkeypatch, tmp_path):
        monkeypatch.setitem(sys.modules, "pypdf", MagicMock())
        pdf_file = tmp_path / "real.pdf"
        pdf_file.write_bytes(b"%PDF")
        from core.document_provider import PDFDocumentProvider
        provider = PDFDocumentProvider(pdf_file)
        assert await provider.health_check() is True


# ============================================================
# TextDocumentProvider
# ============================================================

class TestTextDocumentProvider:
    from core.document_provider import TextDocumentProvider

    @pytest.mark.asyncio
    async def test_reads_txt_file_returns_chunks(self, tmp_path):
        from core.document_provider import TextDocumentProvider
        f = tmp_path / "doc.txt"
        f.write_text(_words(60), encoding="utf-8")
        provider = TextDocumentProvider(f, chunk_size=20, chunk_overlap=2)
        docs = await provider.load()
        assert len(docs) >= 1
        assert docs[0].source_document == "doc.txt"

    @pytest.mark.asyncio
    async def test_glob_filters_by_extension(self, tmp_path):
        from core.document_provider import TextDocumentProvider
        (tmp_path / "a.txt").write_text(_words(30), encoding="utf-8")
        (tmp_path / "b.md").write_text(_words(30), encoding="utf-8")
        provider = TextDocumentProvider(tmp_path, glob="*.txt",
                                         chunk_size=20, chunk_overlap=2)
        docs = await provider.load()
        names = {d.source_document for d in docs}
        assert "a.txt" in names
        assert "b.md" not in names

    @pytest.mark.asyncio
    async def test_glob_md_loads_md_files(self, tmp_path):
        from core.document_provider import TextDocumentProvider
        (tmp_path / "a.txt").write_text(_words(30), encoding="utf-8")
        (tmp_path / "b.md").write_text(_words(30), encoding="utf-8")
        provider = TextDocumentProvider(tmp_path, glob="*.md",
                                         chunk_size=20, chunk_overlap=2)
        docs = await provider.load()
        names = {d.source_document for d in docs}
        assert "b.md" in names
        assert "a.txt" not in names

    @pytest.mark.asyncio
    async def test_unicode_decode_error_tries_latin1(self, tmp_path):
        from core.document_provider import TextDocumentProvider
        f = tmp_path / "doc.txt"
        # Write bytes that are valid latin-1 but not utf-8
        f.write_bytes(b"caf\xe9 " * 20)
        provider = TextDocumentProvider(f, encoding="utf-8",
                                         chunk_size=10, chunk_overlap=1)
        docs = await provider.load()
        # Should succeed via latin-1 fallback
        assert len(docs) >= 1

    @pytest.mark.asyncio
    async def test_empty_file_returns_no_documents(self, tmp_path):
        from core.document_provider import TextDocumentProvider
        f = tmp_path / "empty.txt"
        f.write_text("", encoding="utf-8")
        provider = TextDocumentProvider(f, chunk_size=500)
        docs = await provider.load()
        assert docs == []

    @pytest.mark.asyncio
    async def test_health_check_true_when_matching_files(self, tmp_path):
        from core.document_provider import TextDocumentProvider
        (tmp_path / "a.txt").write_text("x")
        provider = TextDocumentProvider(tmp_path, glob="*.txt")
        assert await provider.health_check() is True

    @pytest.mark.asyncio
    async def test_health_check_false_when_no_matching_files(self, tmp_path):
        from core.document_provider import TextDocumentProvider
        provider = TextDocumentProvider(tmp_path, glob="*.txt")
        assert await provider.health_check() is False

    @pytest.mark.asyncio
    async def test_source_url_is_absolute_path(self, tmp_path):
        from core.document_provider import TextDocumentProvider
        f = tmp_path / "notes.txt"
        f.write_text(_words(30), encoding="utf-8")
        provider = TextDocumentProvider(f, chunk_size=20)
        docs = await provider.load()
        assert docs[0].source_url == str(f.resolve())


# ============================================================
# ConfluenceDocumentProvider
# ============================================================

class TestConfluenceDocumentProvider:
    _BASE  = "https://myorg.atlassian.net"
    _SPACE = "RISK"
    _PAT   = "test-pat"

    def _api_response(self, pages: list[dict]) -> dict:
        return {"results": pages}

    def _page(self, title="AML Policy", page_id="123",
               html_body="<p>Some text here and more words to fill the chunk size</p>"):
        return {
            "id":    page_id,
            "title": title,
            "body":  {"storage": {"value": html_body}},
        }

    @pytest.mark.asyncio
    async def test_load_calls_correct_api_endpoint(self):
        from core.document_provider import ConfluenceDocumentProvider
        resp_data = self._api_response([self._page(html_body="<p>" + _words(30) + "</p>")])

        ctx, mock_client, _ = _mock_async_client(json_data=resp_data)
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = ConfluenceDocumentProvider(
                self._BASE, self._SPACE,
                page_titles=["AML Policy"], pat=self._PAT
            )
            await provider.load()

        call_url = mock_client.get.call_args.args[0]
        assert "content" in call_url
        assert self._BASE in call_url

    @pytest.mark.asyncio
    async def test_bearer_auth_header_used(self):
        from core.document_provider import ConfluenceDocumentProvider
        resp_data = self._api_response([self._page(html_body="<p>" + _words(30) + "</p>")])

        ctx, mock_client, _ = _mock_async_client(json_data=resp_data)
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = ConfluenceDocumentProvider(
                self._BASE, self._SPACE,
                page_titles=["AML Policy"], pat=self._PAT
            )
            await provider.load()

        headers = mock_client.get.call_args.kwargs.get("headers", {})
        assert headers.get("Authorization") == f"Bearer {self._PAT}"

    @pytest.mark.asyncio
    async def test_html_stripped_from_body(self):
        from core.document_provider import ConfluenceDocumentProvider
        html_body = "<h1>Title</h1><p>" + _words(30) + "</p><script>alert(1)</script>"
        resp_data = self._api_response([self._page(html_body=html_body)])

        ctx, _, _ = _mock_async_client(json_data=resp_data)
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = ConfluenceDocumentProvider(
                self._BASE, self._SPACE,
                page_titles=["AML Policy"], pat=self._PAT,
                chunk_size=20
            )
            docs = await provider.load()

        assert docs
        for doc in docs:
            assert "<" not in doc.text
            assert "alert" not in doc.text

    @pytest.mark.asyncio
    async def test_source_document_format(self):
        from core.document_provider import ConfluenceDocumentProvider
        resp_data = self._api_response([
            self._page("AML Policy", html_body="<p>" + _words(30) + "</p>")
        ])

        ctx, _, _ = _mock_async_client(json_data=resp_data)
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = ConfluenceDocumentProvider(
                self._BASE, self._SPACE,
                page_titles=["AML Policy"], pat=self._PAT, chunk_size=20
            )
            docs = await provider.load()

        assert docs[0].source_document == f"{self._SPACE}/AML Policy"

    @pytest.mark.asyncio
    async def test_401_raises_document_provider_error(self):
        from core.document_provider import ConfluenceDocumentProvider

        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_resp.json.return_value = {}

        mock_client = AsyncMock()
        mock_client.get.return_value = mock_resp

        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=mock_client)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = ConfluenceDocumentProvider(
                self._BASE, self._SPACE,
                page_titles=["AML Policy"], pat=self._PAT
            )
            with pytest.raises(DocumentProviderError, match="auth failed"):
                await provider.load()

    @pytest.mark.asyncio
    async def test_404_appended_to_errors_continues(self):
        from core.document_provider import ConfluenceDocumentProvider

        resp_404 = MagicMock()
        resp_404.status_code = 404
        resp_404.json.return_value = {}

        mock_client = AsyncMock()
        mock_client.get.return_value = resp_404

        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=mock_client)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = ConfluenceDocumentProvider(
                self._BASE, self._SPACE,
                page_titles=["Missing Page"], pat=self._PAT
            )
            docs = await provider.load()

        assert docs == []
        assert len(provider.errors) == 1
        assert "Missing Page" in provider.errors[0]

    @pytest.mark.asyncio
    async def test_page_titles_none_loads_all_space_pages(self):
        from core.document_provider import ConfluenceDocumentProvider
        resp_data = self._api_response([
            self._page("Page A", "1", "<p>" + _words(30) + "</p>"),
            self._page("Page B", "2", "<p>" + _words(30) + "</p>"),
        ])

        ctx, mock_client, _ = _mock_async_client(json_data=resp_data)
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = ConfluenceDocumentProvider(
                self._BASE, self._SPACE,
                page_titles=None, pat=self._PAT, chunk_size=20
            )
            docs = await provider.load()

        # Should have loaded both pages
        sources = {d.source_document for d in docs}
        assert f"{self._SPACE}/Page A" in sources
        assert f"{self._SPACE}/Page B" in sources
        # No title param used — fetches all
        call_params = mock_client.get.call_args.kwargs.get("params", {})
        assert "title" not in call_params

    @pytest.mark.asyncio
    async def test_reads_confluence_pat_from_env(self, monkeypatch):
        from core.document_provider import ConfluenceDocumentProvider
        monkeypatch.setenv("CONFLUENCE_PAT", "env-pat-value")
        resp_data = self._api_response([self._page(html_body="<p>" + _words(30) + "</p>")])

        ctx, mock_client, _ = _mock_async_client(json_data=resp_data)
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = ConfluenceDocumentProvider(
                self._BASE, self._SPACE, page_titles=["P"], pat=None
            )
            await provider.load()

        headers = mock_client.get.call_args.kwargs.get("headers", {})
        assert "env-pat-value" in headers.get("Authorization", "")

    @pytest.mark.asyncio
    async def test_health_check_true_on_200(self):
        from core.document_provider import ConfluenceDocumentProvider
        ctx, _, _ = _mock_async_client(status=200)
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = ConfluenceDocumentProvider(self._BASE, self._SPACE, pat=self._PAT)
            assert await provider.health_check() is True

    @pytest.mark.asyncio
    async def test_health_check_false_on_error(self):
        from core.document_provider import ConfluenceDocumentProvider
        ctx, mock_client, _ = _mock_async_client()
        mock_client.get.side_effect = Exception("connection refused")
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = ConfluenceDocumentProvider(self._BASE, self._SPACE, pat=self._PAT)
            assert await provider.health_check() is False


# ============================================================
# URLDocumentProvider
# ============================================================

class TestURLDocumentProvider:
    _URL = "https://example.com/policy"

    @pytest.mark.asyncio
    async def test_fetches_url_and_strips_html(self):
        from core.document_provider import URLDocumentProvider
        html_text = "<html><body><p>" + _words(40) + "</p></body></html>"

        ctx, _, _ = _mock_async_client(text=html_text)
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = URLDocumentProvider([self._URL], chunk_size=20)
            docs = await provider.load()

        assert docs
        for doc in docs:
            assert "<" not in doc.text

    @pytest.mark.asyncio
    async def test_script_and_style_tags_removed(self):
        from core.document_provider import URLDocumentProvider
        html_text = (
            "<script>malicious()</script>"
            "<style>.hidden{display:none}</style>"
            "<p>" + _words(40) + "</p>"
        )
        ctx, _, _ = _mock_async_client(text=html_text)
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = URLDocumentProvider([self._URL], chunk_size=20)
            docs = await provider.load()

        full = " ".join(d.text for d in docs)
        assert "malicious" not in full
        assert "hidden" not in full

    @pytest.mark.asyncio
    async def test_source_document_uses_hostname_and_path(self):
        from core.document_provider import URLDocumentProvider
        ctx, _, _ = _mock_async_client(text="<p>" + _words(40) + "</p>")
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = URLDocumentProvider(
                ["https://example.com/policy?ref=home"], chunk_size=20
            )
            docs = await provider.load()

        assert docs[0].source_document == "example.com/policy"
        assert "ref=home" not in docs[0].source_document

    @pytest.mark.asyncio
    async def test_timeout_appended_to_errors_continues(self):
        from core.document_provider import URLDocumentProvider
        import httpx

        ctx, mock_client, _ = _mock_async_client()
        mock_client.get.side_effect = httpx.TimeoutException("timed out")
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = URLDocumentProvider([self._URL])
            docs = await provider.load()

        assert docs == []
        assert any("Timeout" in e or "imeout" in e for e in provider.errors)

    @pytest.mark.asyncio
    async def test_http_error_appended_to_errors_continues(self):
        from core.document_provider import URLDocumentProvider

        ctx, _, _ = _mock_async_client(status=404)
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = URLDocumentProvider([self._URL])
            docs = await provider.load()

        assert docs == []
        assert len(provider.errors) == 1
        assert "404" in provider.errors[0]

    @pytest.mark.asyncio
    async def test_metadata_contains_url_and_fetched_at(self):
        from core.document_provider import URLDocumentProvider
        ctx, _, _ = _mock_async_client(text="<p>" + _words(40) + "</p>")
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = URLDocumentProvider([self._URL], chunk_size=20)
            docs = await provider.load()

        assert "url" in docs[0].metadata
        assert "fetched_at" in docs[0].metadata
        assert docs[0].metadata["url"] == self._URL

    @pytest.mark.asyncio
    async def test_multiple_urls_all_fetched(self):
        from core.document_provider import URLDocumentProvider
        urls = ["https://a.com/x", "https://b.com/y"]

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "<p>" + _words(40) + "</p>"
        mock_resp.raise_for_status.return_value = None

        mock_client = AsyncMock()
        mock_client.get.return_value = mock_resp

        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=mock_client)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = URLDocumentProvider(urls, chunk_size=20)
            docs = await provider.load()

        assert mock_client.get.call_count == 2
        sources = {d.source_document for d in docs}
        assert "a.com/x" in sources
        assert "b.com/y" in sources

    @pytest.mark.asyncio
    async def test_health_check_head_request_to_first_url(self):
        from core.document_provider import URLDocumentProvider
        ctx, mock_client, _ = _mock_async_client(status=200)
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = URLDocumentProvider([self._URL])
            result = await provider.health_check()

        assert result is True
        mock_client.head.assert_called_once()
        assert self._URL in str(mock_client.head.call_args)

    @pytest.mark.asyncio
    async def test_health_check_false_on_exception(self):
        from core.document_provider import URLDocumentProvider
        ctx, mock_client, _ = _mock_async_client()
        mock_client.head.side_effect = Exception("refused")
        with patch("core.document_provider.httpx.AsyncClient", return_value=ctx):
            provider = URLDocumentProvider([self._URL])
            assert await provider.health_check() is False

    @pytest.mark.asyncio
    async def test_health_check_false_when_no_urls(self):
        from core.document_provider import URLDocumentProvider
        provider = URLDocumentProvider([])
        assert await provider.health_check() is False


# ============================================================
# WordDocumentProvider
# ============================================================

class TestWordDocumentProvider:
    def _mock_docx_module(self, paragraph_texts: list[str]):
        mock_para_list = []
        for t in paragraph_texts:
            p = MagicMock()
            p.text = t
            mock_para_list.append(p)

        mock_doc = MagicMock()
        mock_doc.paragraphs = mock_para_list

        mock_docx_mod = MagicMock()
        mock_docx_mod.Document.return_value = mock_doc
        return mock_docx_mod, mock_doc

    @pytest.mark.asyncio
    async def test_extracts_paragraph_text(self, monkeypatch, tmp_path):
        words = [_words(30)] * 3
        mock_mod, _ = self._mock_docx_module(words)
        monkeypatch.setitem(sys.modules, "docx", mock_mod)

        docx_file = tmp_path / "policy.docx"
        docx_file.write_bytes(b"PK\x03\x04")  # fake .docx

        from core.document_provider import WordDocumentProvider
        provider = WordDocumentProvider(docx_file, chunk_size=20, chunk_overlap=2)
        docs = await provider.load()

        assert docs
        assert docs[0].source_document == "policy.docx"

    @pytest.mark.asyncio
    async def test_chunks_long_document(self, monkeypatch, tmp_path):
        # 3 paragraphs of 50 words each → 150 words → multiple 20-word chunks
        words = [_words(50)] * 3
        mock_mod, _ = self._mock_docx_module(words)
        monkeypatch.setitem(sys.modules, "docx", mock_mod)

        docx_file = tmp_path / "big.docx"
        docx_file.write_bytes(b"PK\x03\x04")

        from core.document_provider import WordDocumentProvider
        provider = WordDocumentProvider(docx_file, chunk_size=20, chunk_overlap=2)
        docs = await provider.load()
        assert len(docs) > 1

    @pytest.mark.asyncio
    async def test_import_error_raises_document_provider_error(self, monkeypatch, tmp_path):
        # Remove docx from sys.modules and block import
        monkeypatch.delitem(sys.modules, "docx", raising=False)
        real_import = builtins.__import__

        def _import(name, *args, **kwargs):
            if name == "docx":
                raise ImportError("No module named 'docx'")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _import)

        docx_file = tmp_path / "f.docx"
        docx_file.write_bytes(b"PK")

        from core.document_provider import WordDocumentProvider
        provider = WordDocumentProvider(docx_file)
        with pytest.raises(DocumentProviderError, match="python-docx not installed"):
            await provider.load()

    @pytest.mark.asyncio
    async def test_health_check_true_when_docx_exists(self, monkeypatch, tmp_path):
        monkeypatch.setitem(sys.modules, "docx", MagicMock())
        docx_file = tmp_path / "f.docx"
        docx_file.write_bytes(b"PK")
        from core.document_provider import WordDocumentProvider
        provider = WordDocumentProvider(docx_file)
        assert await provider.health_check() is True

    @pytest.mark.asyncio
    async def test_health_check_false_when_no_docx(self, monkeypatch, tmp_path):
        monkeypatch.setitem(sys.modules, "docx", MagicMock())
        from core.document_provider import WordDocumentProvider
        provider = WordDocumentProvider(tmp_path)
        assert await provider.health_check() is False


# ============================================================
# get_document_provider factory
# ============================================================

class TestGetDocumentProvider:
    def test_type_pdf_returns_pdf_provider(self, tmp_path):
        from core.document_provider import PDFDocumentProvider
        result = get_document_provider({"type": "pdf", "path": str(tmp_path)})
        assert isinstance(result, PDFDocumentProvider)

    def test_type_text_returns_text_provider(self, tmp_path):
        from core.document_provider import TextDocumentProvider
        result = get_document_provider({"type": "text", "path": str(tmp_path)})
        assert isinstance(result, TextDocumentProvider)

    def test_type_confluence_returns_confluence_provider(self):
        from core.document_provider import ConfluenceDocumentProvider
        result = get_document_provider({
            "type": "confluence",
            "base_url": "https://org.atlassian.net",
            "space_key": "RISK",
        })
        assert isinstance(result, ConfluenceDocumentProvider)

    def test_type_url_returns_url_provider(self):
        from core.document_provider import URLDocumentProvider
        result = get_document_provider({
            "type": "url",
            "urls": ["https://example.com"],
        })
        assert isinstance(result, URLDocumentProvider)

    def test_type_word_returns_word_provider(self, tmp_path):
        from core.document_provider import WordDocumentProvider
        result = get_document_provider({"type": "word", "path": str(tmp_path)})
        assert isinstance(result, WordDocumentProvider)

    def test_unknown_type_raises_error(self):
        with pytest.raises(DocumentProviderError, match="Unknown source type"):
            get_document_provider({"type": "sharepoint"})

    def test_pdf_missing_path_raises_error(self):
        with pytest.raises(DocumentProviderError, match="path"):
            get_document_provider({"type": "pdf"})

    def test_text_missing_path_raises_error(self):
        with pytest.raises(DocumentProviderError, match="path"):
            get_document_provider({"type": "text"})

    def test_confluence_missing_base_url_raises_error(self):
        with pytest.raises(DocumentProviderError, match="base_url"):
            get_document_provider({"type": "confluence", "space_key": "RISK"})

    def test_confluence_missing_space_key_raises_error(self):
        with pytest.raises(DocumentProviderError, match="space_key"):
            get_document_provider({
                "type": "confluence",
                "base_url": "https://org.atlassian.net",
            })

    def test_url_missing_urls_raises_error(self):
        with pytest.raises(DocumentProviderError, match="urls"):
            get_document_provider({"type": "url"})

    def test_word_missing_path_raises_error(self):
        with pytest.raises(DocumentProviderError, match="path"):
            get_document_provider({"type": "word"})

    def test_empty_type_raises_error(self):
        with pytest.raises(DocumentProviderError):
            get_document_provider({})

    def test_pdf_glob_passed_through(self, tmp_path):
        from core.document_provider import PDFDocumentProvider
        result = get_document_provider({
            "type": "pdf", "path": str(tmp_path), "glob": "*.PDF"
        })
        assert isinstance(result, PDFDocumentProvider)
        assert result._glob == "*.PDF"

    def test_confluence_page_titles_passed_through(self):
        from core.document_provider import ConfluenceDocumentProvider
        result = get_document_provider({
            "type": "confluence",
            "base_url": "https://org.atlassian.net",
            "space_key": "RISK",
            "page_titles": ["AML Policy", "KYC Guide"],
        })
        assert isinstance(result, ConfluenceDocumentProvider)
        assert result._page_titles == ["AML Policy", "KYC Guide"]
