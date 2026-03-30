"""
core/jira_fetcher.py
====================
Jira REST API v3 connector.
Fetches ticket content and returns structured data for Agent 1.

Usage:
    fetcher = JiraFetcher(base_url="https://your-org.atlassian.net", pat="your-pat")
    raw = await fetcher.fetch("PROJ-1234")
"""

from __future__ import annotations

import os
import re

import httpx

from core.contracts import AcceptanceCriterion


class JiraFetchError(Exception):
    pass


class JiraFetcher:
    """
    Fetches Jira ticket data via REST API v3.
    Auth: Personal Access Token (PAT) via Bearer header.
    All methods are async — call with await inside an asyncio context.
    """

    def __init__(self, base_url: str | None = None, pat: str | None = None):
        self.base_url = (base_url or os.environ.get("JIRA_BASE_URL", "")).rstrip("/")
        self.pat      = pat or os.environ.get("JIRA_PAT", "")

        if not self.base_url:
            raise JiraFetchError("JIRA_BASE_URL not set. Pass base_url or set env var.")
        if not self.pat:
            raise JiraFetchError("JIRA_PAT not set. Pass pat or set env var.")

        self._headers = {
            "Authorization": f"Bearer {self.pat}",
            "Accept": "application/json",
        }

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    async def fetch(self, ticket_url_or_id: str) -> dict:
        """
        Main entry point. Accepts either:
          - A full URL: https://org.atlassian.net/browse/PROJ-1234
          - A ticket ID: PROJ-1234

        Returns a structured dict ready for Agent 1 to score.
        Keys: ticket_id, summary, description, acceptance_criteria,
              linked_issues, labels, raw_fields
        """
        ticket_id = self._extract_ticket_id(ticket_url_or_id)

        async with httpx.AsyncClient(timeout=30.0) as client:
            fields = await self._fetch_issue(client, ticket_id)

        return {
            "ticket_id":           ticket_id,
            "summary":             fields.get("summary", ""),
            "description":         self._extract_description(fields.get("description")),
            "acceptance_criteria": self._extract_ac(fields),
            "linked_issues":       self._extract_linked(fields.get("issuelinks", [])),
            "labels":              fields.get("labels", []),
            "raw_fields":          fields,
        }

    # ------------------------------------------------------------------
    # Private — API calls
    # ------------------------------------------------------------------

    async def _fetch_issue(self, client: httpx.AsyncClient, ticket_id: str) -> dict:
        url = f"{self.base_url}/rest/api/3/issue/{ticket_id}"
        params = {
            "fields": "summary,description,labels,issuelinks,comment,status,priority,customfield_10016"
            # customfield_10016 = story points; add your AC custom field here if non-standard
        }
        resp = await client.get(url, headers=self._headers, params=params)
        self._raise_for_status(resp, ticket_id)
        return resp.json().get("fields", {})

    # ------------------------------------------------------------------
    # Private — parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_ticket_id(raw: str) -> str:
        """Pull PROJ-1234 from a URL or pass through a bare ID."""
        match = re.search(r"([A-Z][A-Z0-9]+-\d+)", raw)
        if not match:
            raise JiraFetchError(f"Cannot extract ticket ID from: {raw!r}")
        return match.group(1)

    @staticmethod
    def _extract_description(adf: dict | None) -> str:
        """
        Convert Atlassian Document Format (ADF) JSON to plain text.
        ADF is nested: document → content[] → paragraph → content[] → text
        """
        if not adf or not isinstance(adf, dict):
            return ""

        parts: list[str] = []

        def walk(node: dict) -> None:
            if node.get("type") == "text":
                parts.append(node.get("text", ""))
            for child in node.get("content", []):
                walk(child)
            if node.get("type") in ("paragraph", "heading", "listItem", "bulletList"):
                parts.append("\n")

        walk(adf)
        return "".join(parts).strip()

    def _extract_ac(self, fields: dict) -> list[AcceptanceCriterion]:
        """
        Try multiple strategies to find acceptance criteria:
        1. Dedicated AC custom field (common in Jira Software)
        2. Sections in description starting with "Acceptance Criteria", "AC:", "Given/When/Then"
        3. Checklist items in description
        Falls back to empty list if nothing found (Agent 1 will penalise this).
        """
        ac_items: list[str] = []

        # Strategy 1: custom field (adjust field key for your Jira instance)
        for key in ("customfield_10200", "customfield_10300", "customfield_ac"):
            val = fields.get(key)
            if val:
                ac_items.extend(self._parse_ac_field(val))
                break

        # Strategy 2: description parsing
        if not ac_items:
            desc = self._extract_description(fields.get("description"))
            ac_items = self._parse_ac_from_description(desc)

        return [self._score_ac(item) for item in ac_items]

    @staticmethod
    def _parse_ac_field(val: dict | str) -> list[str]:
        """Parse a dedicated AC custom field (ADF or plain string)."""
        if isinstance(val, str):
            return [line.strip() for line in val.split("\n") if line.strip()]
        if isinstance(val, dict):
            parts: list[str] = []
            def walk(node: dict) -> None:
                if node.get("type") == "text":
                    parts.append(node.get("text", ""))
                for child in node.get("content", []):
                    walk(child)
            walk(val)
            text = "".join(parts)
            return [line.strip() for line in text.split("\n") if line.strip()]
        return []

    @staticmethod
    def _parse_ac_from_description(desc: str) -> list[str]:
        """Extract AC lines from free-text description."""
        if not desc:
            return []

        lines = desc.split("\n")
        in_ac_section = False
        items: list[str] = []
        ac_headers = re.compile(
            r"(acceptance criteria|ac:|given|when|then|definition of done|dod)",
            re.IGNORECASE
        )

        for line in lines:
            stripped = line.strip()
            if not in_ac_section and ac_headers.search(stripped):
                in_ac_section = True
                continue
            if in_ac_section and stripped:
                # Stop at next major section header
                if re.match(r"^#+\s", stripped) or re.match(r"^[A-Z][^a-z]{2,}:", stripped):
                    break
                # Remove bullet/checklist markers
                clean = re.sub(r"^[-*•\[\]xX✓✗\d+\.]+\s*", "", stripped)
                if clean:
                    items.append(clean)

        return items

    @staticmethod
    def _score_ac(text: str) -> AcceptanceCriterion:
        """
        Heuristic scoring of a single AC item.
        is_testable: True if it contains a measurable outcome or given/when/then structure.
        ambiguity_score: higher = more vague.
        """
        vague_words = ["should", "maybe", "might", "could", "appropriate", "reasonable", "etc"]
        testable_patterns = re.compile(
            r"(given|when|then|assert|verify|must|shall|returns?|raises?|displays?|redirects?|\d+)",
            re.IGNORECASE
        )

        is_testable = bool(testable_patterns.search(text))
        vague_count = sum(1 for w in vague_words if w in text.lower())
        ambiguity = min(1.0, vague_count * 0.25 + (0.5 if not is_testable else 0.0))

        return AcceptanceCriterion(
            text=text,
            is_testable=is_testable,
            ambiguity_score=round(ambiguity, 2),
        )

    @staticmethod
    def _extract_linked(issuelinks: list[dict]) -> list[str]:
        """Extract linked ticket IDs from issuelinks field."""
        ids: list[str] = []
        for link in issuelinks:
            for direction in ("inwardIssue", "outwardIssue"):
                issue = link.get(direction, {})
                key = issue.get("key")
                if key:
                    ids.append(key)
        return ids

    @staticmethod
    def _raise_for_status(resp: httpx.Response, ticket_id: str) -> None:
        if resp.status_code == 401:
            raise JiraFetchError(f"Jira auth failed for {ticket_id}. Check JIRA_PAT.")
        if resp.status_code == 404:
            raise JiraFetchError(f"Ticket {ticket_id} not found. Check JIRA_BASE_URL and ticket ID.")
        if resp.status_code >= 400:
            raise JiraFetchError(f"Jira API error {resp.status_code} for {ticket_id}: {resp.text[:200]}")
