"""
core/git_fetcher.py
===================
GitHub REST API connector.
Fetches PR diff, file tree, existing tests, and requirements files for Agent 2.

Usage:
    fetcher = GitFetcher(token="ghp_...")
    raw = await fetcher.fetch("https://github.com/org/repo/pull/42")
"""

from __future__ import annotations

import os
import re
from base64 import b64decode

import httpx


class GitFetchError(Exception):
    pass


class GitFetcher:
    """
    Fetches PR/branch data via GitHub REST API.
    Auth: Personal Access Token (ghp_...) via Bearer header.
    All methods are async.
    """

    API_BASE = "https://api.github.com"

    def __init__(self, token: str | None = None):
        self.token = token or os.environ.get("GITHUB_PAT", "")
        if not self.token:
            raise GitFetchError("GITHUB_PAT not set. Pass token or set env var.")

        self._headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    async def fetch(self, pr_url_or_branch: str) -> dict:
        """
        Main entry point. Accepts:
          - PR URL:     https://github.com/org/repo/pull/42
          - Branch URL: https://github.com/org/repo/tree/feature/my-branch

        Returns structured dict for Agent 2:
          owner, repo, pr_number (or branch), diff_files, changed_files,
          existing_test_files, requirements_files, pr_description
        """
        parsed = self._parse_url(pr_url_or_branch)

        async with httpx.AsyncClient(timeout=60.0) as client:
            if parsed["type"] == "pr":
                return await self._fetch_pr(client, parsed)
            else:
                return await self._fetch_branch(client, parsed)

    # ------------------------------------------------------------------
    # PR path
    # ------------------------------------------------------------------

    async def _fetch_pr(self, client: httpx.AsyncClient, parsed: dict) -> dict:
        owner, repo, pr_number = parsed["owner"], parsed["repo"], parsed["number"]

        pr_meta   = await self._get_pr_meta(client, owner, repo, pr_number)
        diff_files = await self._get_pr_files(client, owner, repo, pr_number)
        base_sha  = pr_meta.get("base", {}).get("sha", "")

        changed_paths = [f["filename"] for f in diff_files]
        py_changed    = [p for p in changed_paths if p.endswith(".py")]
        test_files    = [p for p in changed_paths if self._is_test_file(p)]
        req_files     = await self._fetch_requirements_files(client, owner, repo, base_sha)

        return {
            "owner":               owner,
            "repo":                repo,
            "pr_number":           pr_number,
            "pr_description":      pr_meta.get("body") or "",
            "base_sha":            base_sha,
            "head_sha":            pr_meta.get("head", {}).get("sha", ""),
            "diff_files":          diff_files,               # full file diffs
            "changed_files":       changed_paths,            # all changed paths
            "python_files_changed": py_changed,              # .py only
            "existing_test_files": test_files,               # test_*.py / *_test.py in diff
            "requirements_files":  req_files,                # content of req files
            "total_files_changed": len(changed_paths),
            "total_lines_changed": sum(
                f.get("additions", 0) + f.get("deletions", 0) for f in diff_files
            ),
        }

    async def _get_pr_meta(self, client: httpx.AsyncClient, owner: str, repo: str, pr_number: int) -> dict:
        url  = f"{self.API_BASE}/repos/{owner}/{repo}/pulls/{pr_number}"
        resp = await client.get(url, headers=self._headers)
        self._raise_for_status(resp, f"PR #{pr_number}")
        return resp.json()

    async def _get_pr_files(self, client: httpx.AsyncClient, owner: str, repo: str, pr_number: int) -> list[dict]:
        """
        GitHub paginates at 30 files. Fetch all pages.
        Each file entry contains: filename, status, additions, deletions, patch (the actual diff).
        """
        files: list[dict] = []
        page = 1
        while True:
            url    = f"{self.API_BASE}/repos/{owner}/{repo}/pulls/{pr_number}/files"
            params = {"per_page": 100, "page": page}
            resp   = await client.get(url, headers=self._headers, params=params)
            self._raise_for_status(resp, f"PR #{pr_number} files page {page}")
            batch  = resp.json()
            if not batch:
                break
            files.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return files

    # ------------------------------------------------------------------
    # Branch path
    # ------------------------------------------------------------------

    async def _fetch_branch(self, client: httpx.AsyncClient, parsed: dict) -> dict:
        owner, repo, branch = parsed["owner"], parsed["repo"], parsed["branch"]

        compare = await self._get_branch_compare(client, owner, repo, branch)
        diff_files = compare.get("files", [])
        base_sha   = compare.get("base_commit", {}).get("sha", "")

        changed_paths = [f["filename"] for f in diff_files]
        py_changed    = [p for p in changed_paths if p.endswith(".py")]
        test_files    = [p for p in changed_paths if self._is_test_file(p)]
        req_files     = await self._fetch_requirements_files(client, owner, repo, base_sha)

        return {
            "owner":               owner,
            "repo":                repo,
            "branch":              branch,
            "pr_number":           None,
            "pr_description":      "",
            "base_sha":            base_sha,
            "head_sha":            compare.get("head_commit", {}).get("sha", ""),
            "diff_files":          diff_files,
            "changed_files":       changed_paths,
            "python_files_changed": py_changed,
            "existing_test_files": test_files,
            "requirements_files":  req_files,
            "total_files_changed": len(changed_paths),
            "total_lines_changed": sum(
                f.get("additions", 0) + f.get("deletions", 0) for f in diff_files
            ),
        }

    async def _get_branch_compare(self, client: httpx.AsyncClient, owner: str, repo: str, branch: str) -> dict:
        url  = f"{self.API_BASE}/repos/{owner}/{repo}/compare/main...{branch}"
        resp = await client.get(url, headers=self._headers)
        self._raise_for_status(resp, f"branch {branch}")
        return resp.json()

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------

    async def _fetch_requirements_files(
        self, client: httpx.AsyncClient, owner: str, repo: str, ref: str
    ) -> dict[str, str]:
        """
        Fetch content of requirements files for vulnerability scanning.
        Returns dict of filename → content.
        Looks for: requirements.txt, requirements/*.txt, pyproject.toml, setup.cfg
        """
        candidates = [
            "requirements.txt",
            "requirements/base.txt",
            "requirements/production.txt",
            "pyproject.toml",
            "setup.cfg",
            "setup.py",
        ]
        result: dict[str, str] = {}
        for path in candidates:
            content = await self._get_file_content(client, owner, repo, path, ref)
            if content is not None:
                result[path] = content
        return result

    async def _get_file_content(
        self, client: httpx.AsyncClient, owner: str, repo: str, path: str, ref: str
    ) -> str | None:
        """Fetch a single file's content. Returns None if file doesn't exist."""
        url    = f"{self.API_BASE}/repos/{owner}/{repo}/contents/{path}"
        params = {"ref": ref} if ref else {}
        resp   = await client.get(url, headers=self._headers, params=params)
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            return None
        data    = resp.json()
        content = data.get("content", "")
        if data.get("encoding") == "base64":
            return b64decode(content).decode("utf-8", errors="replace")
        return content

    @staticmethod
    def _parse_url(url: str) -> dict:
        """
        Parse GitHub URL into components.
        Supports:
          https://github.com/org/repo/pull/42
          https://github.com/org/repo/tree/branch-name
          https://github.com/org/repo/compare/main...feature-branch
        """
        pr_match = re.match(
            r"https?://github\.com/([^/]+)/([^/]+)/pull/(\d+)", url
        )
        if pr_match:
            return {
                "type":   "pr",
                "owner":  pr_match.group(1),
                "repo":   pr_match.group(2),
                "number": int(pr_match.group(3)),
            }

        branch_match = re.match(
            r"https?://github\.com/([^/]+)/([^/]+)/(?:tree|compare/[^.]+\.\.\.)([\w/.\-]+)", url
        )
        if branch_match:
            return {
                "type":   "branch",
                "owner":  branch_match.group(1),
                "repo":   branch_match.group(2),
                "branch": branch_match.group(3).lstrip("/"),
            }

        raise GitFetchError(
            f"Cannot parse GitHub URL: {url!r}. "
            "Expected format: .../pull/N or .../tree/branch-name"
        )

    @staticmethod
    def _is_test_file(path: str) -> bool:
        filename = path.split("/")[-1]
        return filename.startswith("test_") or filename.endswith("_test.py")

    @staticmethod
    def _raise_for_status(resp: httpx.Response, context: str) -> None:
        if resp.status_code == 401:
            raise GitFetchError(f"GitHub auth failed for {context}. Check GITHUB_PAT.")
        if resp.status_code == 404:
            raise GitFetchError(f"Not found: {context}. Check repo visibility and URL.")
        if resp.status_code == 403:
            raise GitFetchError(f"GitHub rate limit or permission denied for {context}.")
        if resp.status_code >= 400:
            raise GitFetchError(f"GitHub API error {resp.status_code} for {context}: {resp.text[:200]}")
