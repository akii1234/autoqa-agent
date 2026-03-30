"""
tests/unit/test_git_fetcher.py
================================
Unit tests for core/git_fetcher.py.
All HTTP calls mocked — no real GitHub connection.

Run: pytest tests/unit/test_git_fetcher.py -v
"""

from __future__ import annotations

import pytest
from unittest.mock import MagicMock

import httpx

from core.git_fetcher import GitFetcher, GitFetchError


@pytest.fixture
def fetcher() -> GitFetcher:
    return GitFetcher(token="ghp_test_token")


class TestParseUrl:
    def test_pr_url(self):
        parsed = GitFetcher._parse_url("https://github.com/hsbc/risk-platform/pull/42")
        assert parsed["type"] == "pr"
        assert parsed["owner"] == "hsbc"
        assert parsed["repo"] == "risk-platform"
        assert parsed["number"] == 42

    def test_branch_tree_url(self):
        parsed = GitFetcher._parse_url("https://github.com/hsbc/risk-platform/tree/feature/ctr-fix")
        assert parsed["type"] == "branch"
        assert parsed["branch"] == "feature/ctr-fix"

    def test_invalid_url_raises(self):
        with pytest.raises(GitFetchError, match="Cannot parse GitHub URL"):
            GitFetcher._parse_url("https://jira.atlassian.net/browse/RISK-1")


class TestIsTestFile:
    def test_test_prefix(self):
        assert GitFetcher._is_test_file("tests/unit/test_payment.py") is True

    def test_test_suffix(self):
        assert GitFetcher._is_test_file("payment_test.py") is True

    def test_non_test_file(self):
        assert GitFetcher._is_test_file("src/payment/processor.py") is False


class TestRaiseForStatus:
    def test_401_raises(self):
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 401
        with pytest.raises(GitFetchError, match="auth failed"):
            GitFetcher._raise_for_status(resp, "PR #42")

    def test_403_raises(self):
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 403
        with pytest.raises(GitFetchError, match="rate limit"):
            GitFetcher._raise_for_status(resp, "PR #42")

    def test_404_raises(self):
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 404
        with pytest.raises(GitFetchError, match="Not found"):
            GitFetcher._raise_for_status(resp, "PR #42")

    def test_200_ok(self):
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        GitFetcher._raise_for_status(resp, "PR #42")  # no raise


class TestMissingToken:
    def test_no_token_raises(self):
        import os
        env_backup = os.environ.pop("GITHUB_PAT", None)
        try:
            with pytest.raises(GitFetchError, match="GITHUB_PAT not set"):
                GitFetcher(token="")
        finally:
            if env_backup:
                os.environ["GITHUB_PAT"] = env_backup
