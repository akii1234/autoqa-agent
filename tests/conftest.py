# tests/conftest.py
"""
Shared pytest fixtures available to all test modules.
Add fixtures here that are used across unit and integration tests.
"""

import pytest


@pytest.fixture
def sample_jira_raw() -> dict:
    """Minimal Jira raw dict matching what JiraFetcher.fetch() returns."""
    return {
        "ticket_id": "RISK-1234",
        "summary": "Add CTR threshold check to payment processor",
        "description": (
            "Acceptance Criteria\n"
            "Given a transaction amount above INR 10,00,000\n"
            "When the payment is processed\n"
            "Then a CTR flag must be raised and audit log written"
        ),
        "acceptance_criteria": [],   # will be filled by Agent 1
        "linked_issues": ["RISK-100", "RISK-200"],
        "labels": ["risk", "ctr", "aml"],
        "raw_fields": {},
    }


@pytest.fixture
def sample_git_raw() -> dict:
    """Minimal Git raw dict matching what GitFetcher.fetch() returns."""
    return {
        "owner": "hsbc",
        "repo": "risk-platform",
        "pr_number": 42,
        "pr_description": "Adds CTR threshold validation to payment_processor.py",
        "base_sha": "abc123",
        "head_sha": "def456",
        "diff_files": [
            {
                "filename": "src/payments/payment_processor.py",
                "status": "modified",
                "additions": 45,
                "deletions": 12,
                "patch": (
                    "@@ -10,6 +10,20 @@\n"
                    "+def check_ctr_threshold(amount: float) -> bool:\n"
                    '+    """Check if amount triggers CTR reporting."""\n'
                    "+    CTR_THRESHOLD = 1_000_000\n"
                    "+    return amount >= CTR_THRESHOLD\n"
                ),
            }
        ],
        "changed_files": ["src/payments/payment_processor.py"],
        "python_files_changed": ["src/payments/payment_processor.py"],
        "existing_test_files": [],
        "requirements_files": {
            "requirements.txt": "httpx==0.27.0\npydantic==2.7.0\nrequests==2.31.0\n"
        },
        "total_files_changed": 1,
        "total_lines_changed": 57,
    }
