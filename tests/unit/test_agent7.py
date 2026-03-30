"""
tests/unit/test_agent7.py
=========================
Unit tests for agents/agent7/__init__.py — Output Dispatcher.

All dispatch targets use mocked httpx — no real network calls.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.agent7 import (
    _build_github_body,
    _confirm_pytest_files,
    _generate_html_report,
    run,
)
from core.contracts import (
    Agent6Output,
    ConfidenceScoreBreakdown,
    DispatchResult,
    GeneratedTestFile,
    HaltReason,
    HaltReport,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_agent6(
    files: list[GeneratedTestFile] | None = None,
    total: int = 5,
) -> Agent6Output:
    return Agent6Output(
        generated_files=files or [],
        conftest_path="tests/autoqa/conftest.py",
        total_tests_written=total,
    )


def _make_generated_file(
    file_path: str = "tests/autoqa/test_payments.py",
    module: str = "payments.processor",
    test_count: int = 3,
) -> GeneratedTestFile:
    return GeneratedTestFile(
        file_path=file_path,
        module_under_test=module,
        test_count=test_count,
        content="# pytest stub",
        conftest_updated=False,
    )


def _make_context(**overrides) -> dict:
    base = {
        "run_id":           "abc12345",
        "ticket_id":        "RISK-100",
        "pr_url":           "https://github.com/org/repo/pull/42",
        "confidence_score": 75.0,
        "gap_count":        2,
        "gaps":             [],
        "halting_flags":    [],
    }
    return {**base, **overrides}


def _make_halt_report() -> HaltReport:
    breakdown = ConfidenceScoreBreakdown(
        ticket_quality_score=50.0,
        agent2_score=50.0,
        reconciliation_score=50.0,
        composite_score=50.0,
        passed=False,
    )
    return HaltReport(
        run_id="abc",
        confidence_breakdown=breakdown,
        halt_reasons=[HaltReason.LOW_CONFIDENCE],
        ticket_gaps=[],
        code_issues=[],
        reconciliation_gaps=[],
        recommended_actions=["Improve ticket quality"],
    )


# ---------------------------------------------------------------------------
# _build_github_body
# ---------------------------------------------------------------------------

class TestBuildGithubBody:
    def test_contains_ticket_id(self):
        body = _build_github_body(_make_agent6(), _make_context())
        assert "RISK-100" in body

    def test_contains_confidence_score(self):
        body = _build_github_body(_make_agent6(), _make_context(confidence_score=88.0))
        assert "88.0" in body

    def test_contains_test_count(self):
        body = _build_github_body(_make_agent6(total=12), _make_context())
        assert "12" in body

    def test_module_row_included(self):
        gf = _make_generated_file(module="payments.processor", test_count=3)
        body = _build_github_body(_make_agent6(files=[gf]), _make_context())
        assert "payments.processor" in body

    def test_report_link_when_present(self):
        ctx = _make_context(report_path="/output/reports/report.html")
        body = _build_github_body(_make_agent6(), ctx)
        assert "Full SOX report" in body

    def test_no_report_link_when_absent(self):
        ctx = {k: v for k, v in _make_context().items() if k != "report_path"}
        body = _build_github_body(_make_agent6(), ctx)
        assert "Full SOX report" not in body


# ---------------------------------------------------------------------------
# _generate_html_report
# ---------------------------------------------------------------------------

class TestGenerateHtmlReport:
    def test_contains_run_id(self):
        html = _generate_html_report(_make_agent6(), _make_context(), None)
        assert "abc12345" in html

    def test_contains_ticket_id(self):
        html = _generate_html_report(_make_agent6(), _make_context(), None)
        assert "RISK-100" in html

    def test_contains_total_tests(self):
        html = _generate_html_report(_make_agent6(total=7), _make_context(), None)
        assert "7" in html

    def test_halt_section_when_halt_report(self):
        html = _generate_html_report(_make_agent6(), _make_context(), _make_halt_report())
        assert "Halt Report" in html
        assert "confidence_score_below_threshold" in html

    def test_no_halt_section_when_none(self):
        html = _generate_html_report(_make_agent6(), _make_context(), None)
        assert "Halt Report" not in html

    def test_module_table_row(self):
        gf = _make_generated_file(module="risk.scorer")
        html = _generate_html_report(_make_agent6(files=[gf]), _make_context(), None)
        assert "risk.scorer" in html


# ---------------------------------------------------------------------------
# _confirm_pytest_files
# ---------------------------------------------------------------------------

class TestConfirmPytestFiles:
    def test_returns_parent_dir(self, tmp_path):
        f = tmp_path / "test_payments.py"
        f.write_text("# stub")
        gf = _make_generated_file(file_path=str(f))
        errors: list[str] = []
        result = _confirm_pytest_files(_make_agent6(files=[gf]), errors)
        assert result == str(tmp_path)

    def test_missing_file_adds_error(self, tmp_path):
        gf = _make_generated_file(file_path=str(tmp_path / "missing.py"))
        errors: list[str] = []
        _confirm_pytest_files(_make_agent6(files=[gf]), errors)
        assert any("missing.py" in e for e in errors)

    def test_no_files_returns_fallback(self):
        errors: list[str] = []
        result = _confirm_pytest_files(_make_agent6(files=[]), errors)
        assert "autoqa" in result


# ---------------------------------------------------------------------------
# run() — full dispatch
# ---------------------------------------------------------------------------

class TestRun:
    def test_always_returns_dispatch_result(self):
        result = asyncio.run(run(_make_agent6()))
        assert isinstance(result, DispatchResult)

    def test_missing_github_pat_adds_error(self):
        with patch.dict("os.environ", {}, clear=True):
            with patch("agents.agent7.GITHUB_PAT", ""):
                result = asyncio.run(run(_make_agent6(), run_context=_make_context()))
        assert any("GITHUB_PAT" in e for e in result.dispatch_errors)

    def test_missing_jira_pat_adds_error(self):
        with patch.dict("os.environ", {}, clear=True):
            with patch("agents.agent7.JIRA_PAT", ""):
                result = asyncio.run(run(_make_agent6(), run_context=_make_context()))
        assert any("JIRA_PAT" in e for e in result.dispatch_errors)

    def test_github_comment_posted_on_success(self):
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"html_url": "https://github.com/org/repo/issues/42#comment-1"}

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_resp)

        ctx = _make_context(github_pat="fake-token", jira_pat="")
        with patch("agents.agent7.httpx.AsyncClient", return_value=mock_client):
            with patch("agents.agent7.JIRA_PAT", ""):
                result = asyncio.run(run(_make_agent6(), run_context=ctx))

        assert result.github_comment_url == "https://github.com/org/repo/issues/42#comment-1"

    def test_bad_pr_url_adds_error(self):
        ctx = _make_context(github_pat="fake-token", pr_url="not-a-url")
        with patch("agents.agent7.JIRA_PAT", ""):
            result = asyncio.run(run(_make_agent6(), run_context=ctx))
        assert any("PR URL" in e or "github" in e.lower() for e in result.dispatch_errors)

    def test_jira_comment_posted_on_success(self):
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"id": "999"}

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_resp)

        ctx = _make_context(jira_pat="fake", jira_base_url="https://jira.example.com", github_pat="")
        with patch("agents.agent7.httpx.AsyncClient", return_value=mock_client):
            with patch("agents.agent7.GITHUB_PAT", ""):
                result = asyncio.run(run(_make_agent6(), run_context=ctx))

        assert result.jira_comment_id == "999"

    def test_sox_report_written(self, tmp_path):
        ctx = _make_context(github_pat="", jira_pat="")
        with patch("agents.agent7.REPORTS_DIR", tmp_path):
            with patch("agents.agent7.GITHUB_PAT", ""):
                with patch("agents.agent7.JIRA_PAT", ""):
                    result = asyncio.run(run(_make_agent6(), run_context=ctx))

        assert result.report_path is not None
        assert Path(result.report_path).exists()
        content = Path(result.report_path).read_text()
        assert "RISK-100" in content

    def test_dispatch_errors_non_fatal(self):
        """Even with all targets failing, run() must return DispatchResult."""
        with patch("agents.agent7.GITHUB_PAT", ""):
            with patch("agents.agent7.JIRA_PAT", ""):
                with patch("agents.agent7.REPORTS_DIR", Path("/nonexistent/path/reports")):
                    result = asyncio.run(run(_make_agent6(), run_context=_make_context()))
        assert isinstance(result, DispatchResult)
        # Should have errors for GitHub and Jira at minimum
        assert len(result.dispatch_errors) >= 2

    def test_halt_report_included_in_html(self, tmp_path):
        ctx = _make_context(github_pat="", jira_pat="")
        with patch("agents.agent7.REPORTS_DIR", tmp_path):
            with patch("agents.agent7.GITHUB_PAT", ""):
                with patch("agents.agent7.JIRA_PAT", ""):
                    result = asyncio.run(
                        run(_make_agent6(), halt_report=_make_halt_report(), run_context=ctx)
                    )

        content = Path(result.report_path).read_text()
        assert "Halt Report" in content

    def test_jira_subtask_created_for_high_gap(self):
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.side_effect = [
            {"id": "888"},         # comment response
            {"key": "RISK-101"},   # subtask response
        ]

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_resp)

        gaps = [{"severity": "high", "description": "Missing auth validation"}]
        ctx = _make_context(jira_pat="fake", jira_base_url="https://jira.example.com", github_pat="", gaps=gaps)

        with patch("agents.agent7.httpx.AsyncClient", return_value=mock_client):
            with patch("agents.agent7.GITHUB_PAT", ""):
                result = asyncio.run(run(_make_agent6(), run_context=ctx))

        assert "RISK-101" in result.jira_subtasks_created

    def test_pytest_files_path_in_result(self, tmp_path):
        f = tmp_path / "test_mod.py"
        f.write_text("# stub")
        gf = _make_generated_file(file_path=str(f))
        ctx = _make_context(github_pat="", jira_pat="")
        with patch("agents.agent7.REPORTS_DIR", tmp_path / "reports"):
            with patch("agents.agent7.GITHUB_PAT", ""):
                with patch("agents.agent7.JIRA_PAT", ""):
                    result = asyncio.run(run(_make_agent6(files=[gf]), run_context=ctx))
        assert result.pytest_files_path == str(tmp_path)
