"""
agents/agent6/__init__.py
=========================
Agent 6 — Test Writer

INPUT:  Agent5Output
OUTPUT: Agent6Output (core/contracts.py)

Converts merged_test_cases into runnable pytest files.
Writes to tests/autoqa/. Creates conftest.py if absent.
Annotates each test with pattern_id and source AC for SOX traceability.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from config.settings import PYTEST_OUTPUT_DIR
from core.contracts import (
    Agent5Output,
    Agent6Output,
    GeneratedTestFile,
    TestCase,
    TestCaseType,
)

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# conftest.py template and known fixture names
# ---------------------------------------------------------------------------

_CONFTEST_FIXTURES: frozenset[str] = frozenset({
    "mock_db_session",
    "mock_kinesis_client",
    "mock_lambda_client",
    "mock_audit_logger",
})

_CONFTEST_TEMPLATE = '''\
"""
Auto-generated conftest.py for AutoQA test suite.
DO NOT EDIT — regenerate with: autoqa run
"""
import pytest
from unittest.mock import MagicMock


@pytest.fixture
def mock_db_session():
    """Shared mock for SQLAlchemy database sessions."""
    return MagicMock()


@pytest.fixture
def mock_kinesis_client():
    """Shared mock for AWS Kinesis client."""
    return MagicMock()


@pytest.fixture
def mock_lambda_client():
    """Shared mock for AWS Lambda client."""
    return MagicMock()


@pytest.fixture
def mock_audit_logger():
    """Shared mock for audit logger."""
    return MagicMock()
'''


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _module_to_filename(module_name: str) -> str:
    """Convert dotted module name to snake_case test filename."""
    return "test_" + module_name.replace(".", "_").replace("/", "_").lower() + ".py"


def _requires_mock_to_fixtures(requires_mock: list[str]) -> list[str]:
    """Map requires_mock dependency names to conftest fixture names."""
    seen:     set[str]  = set()
    fixtures: list[str] = []
    for dep in requires_mock:
        dep_lower = dep.lower()
        if "kinesis" in dep_lower:
            fix = "mock_kinesis_client"
        elif "lambda" in dep_lower:
            fix = "mock_lambda_client"
        elif "rds" in dep_lower or "db" in dep_lower or "session" in dep_lower:
            fix = "mock_db_session"
        elif "audit" in dep_lower or "logger" in dep_lower:
            fix = "mock_audit_logger"
        else:
            fix = None
        if fix and fix not in seen:
            fixtures.append(fix)
            seen.add(fix)
    return fixtures


def _is_parametrize(tc: TestCase) -> bool:
    """Return True if this test case should use @pytest.mark.parametrize."""
    return tc.test_type == TestCaseType.BOUNDARY or "scenario" in tc.inputs


def _safe_name(name: str) -> str:
    """Sanitise an arbitrary string for use as a Python identifier fragment."""
    return name.replace(".", "_").replace("-", "_").replace("/", "_")


# Group key for collecting parametrize-able sibling test cases
class _GroupKey(NamedTuple):
    module_name:   str
    function_name: str
    pattern_id:    str | None
    test_type:     str


def _group_test_cases(test_cases: list[TestCase]) -> list[list[TestCase]]:
    """
    Cluster boundary/scenario test cases by (module, function, pattern, type)
    so they render as a single @pytest.mark.parametrize block.
    Non-parametrize cases remain singletons.
    """
    param_groups: dict[_GroupKey, list[TestCase]] = defaultdict(list)
    singletons:   list[list[TestCase]]             = []

    for tc in test_cases:
        if _is_parametrize(tc):
            key = _GroupKey(
                tc.module_name, tc.function_name,
                tc.pattern_id, tc.test_type.value,
            )
            param_groups[key].append(tc)
        else:
            singletons.append([tc])

    return singletons + list(param_groups.values())


# ---------------------------------------------------------------------------
# Code generation
# ---------------------------------------------------------------------------

def _docstring(tc: TestCase, indent: str = "    ") -> str:
    lines = [f'{indent}"""']
    if tc.source_ac:
        lines.append(f"{indent}AC: {tc.source_ac}")
    elif tc.source_gap:
        lines.append(f"{indent}Gap: {tc.source_gap}")
    lines.append(f"{indent}Risk: {tc.risk_score}")
    lines.append(f"{indent}Pattern: {tc.pattern_id or 'LLM-generated'}")
    lines.append(f'{indent}"""')
    return "\n".join(lines)


def _render_group(group: list[TestCase]) -> str:
    """Render a group of test cases as one pytest function."""
    rep      = group[0]
    fixtures = _requires_mock_to_fixtures(rep.requires_mock)
    fix_str  = ", ".join(fixtures)

    fn_base   = _safe_name(rep.function_name)
    type_base = _safe_name(rep.test_type.value)
    name      = f"test_{fn_base}_{type_base}"

    lines: list[str] = []

    if len(group) > 1 and _is_parametrize(rep):
        scenarios = [tc.inputs.get("scenario", tc.test_id) for tc in group]
        scenarios_repr = ", ".join(f'"{s}"' for s in scenarios)
        lines.append(f'@pytest.mark.parametrize("scenario", [{scenarios_repr}])')
        args = "scenario" + (f", {fix_str}" if fix_str else "")
        lines.append(f"def {name}({args}):")
        lines.append(_docstring(rep))
        lines.append(f"    # {rep.description}")
        lines.append("    pass  # TODO: implement")
    else:
        args = fix_str if fix_str else ""
        lines.append(f"def {name}({args}):")
        lines.append(_docstring(rep))
        lines.append(f"    # {rep.description}")
        lines.append("    pass  # TODO: implement")

    return "\n".join(lines)


def _generate_file_content(
    module_name: str,
    test_cases:  list[TestCase],
    run_id:      str,
) -> tuple[str, int]:
    """Return (file_content, test_count)."""
    first      = test_cases[0]
    source_ac  = first.source_ac  or "N/A"
    risk_score = first.risk_score
    pattern_id = first.pattern_id or "LLM-generated"

    header = (
        f'"""\n'
        f"Auto-generated by AutoQA Agent {run_id}\n"
        f"Module: {module_name}\n"
        f"Source AC: {source_ac}\n"
        f"Risk score: {risk_score}\n"
        f"Pattern used: {pattern_id}\n"
        f"DO NOT EDIT — regenerate with: autoqa run\n"
        f'"""\n'
        f"import pytest\n"
        f"from unittest.mock import patch, MagicMock\n"
    )

    groups = _group_test_cases(test_cases)
    body   = "\n\n\n".join(_render_group(g) for g in groups)
    return header + "\n\n" + body + "\n", len(groups)


# ---------------------------------------------------------------------------
# conftest.py management
# ---------------------------------------------------------------------------

def _ensure_conftest(output_dir: Path) -> str:
    """Create conftest.py if absent; append only missing fixtures if present."""
    conftest_path = output_dir / "conftest.py"

    if not conftest_path.exists():
        conftest_path.write_text(_CONFTEST_TEMPLATE, encoding="utf-8")
        log.info("Created conftest.py at %s", conftest_path)
        return str(conftest_path)

    existing = conftest_path.read_text(encoding="utf-8")
    appended = ""
    for fixture_name in sorted(_CONFTEST_FIXTURES):
        if f"def {fixture_name}" not in existing:
            appended += (
                f"\n\n@pytest.fixture\n"
                f"def {fixture_name}():\n"
                f'    """Auto-appended by AutoQA."""\n'
                f"    return MagicMock()\n"
            )

    if appended:
        conftest_path.write_text(existing + appended, encoding="utf-8")
        log.info("Appended missing fixtures to conftest.py")

    return str(conftest_path)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def run(
    agent5:     Agent5Output,
    output_dir: Path | None = None,
) -> Agent6Output:
    """Convert merged_test_cases into runnable pytest files.

    Args:
        agent5:     Agent5Output containing merged_test_cases.
        output_dir: Override output directory (use tmp_path in tests).

    Returns:
        Agent6Output with list of generated files and total test count.
    """
    out = output_dir or PYTEST_OUTPUT_DIR
    out.mkdir(parents=True, exist_ok=True)

    run_id = datetime.utcnow().strftime("%Y%m%d_%H%M%S")

    # Group by module
    by_module: dict[str, list[TestCase]] = defaultdict(list)
    for tc in agent5.merged_test_cases:
        by_module[tc.module_name].append(tc)

    generated_files: list[GeneratedTestFile] = []

    for module_name, cases in by_module.items():
        filename  = _module_to_filename(module_name)
        file_path = out / filename
        content, test_count = _generate_file_content(module_name, cases, run_id)
        file_path.write_text(content, encoding="utf-8")
        log.info("Wrote %s (%d test functions)", file_path, test_count)

        generated_files.append(
            GeneratedTestFile(
                file_path=str(file_path),
                module_under_test=module_name,
                test_count=test_count,
                content=content,
                conftest_updated=False,
            )
        )

    conftest_path = _ensure_conftest(out)
    total         = sum(f.test_count for f in generated_files)

    return Agent6Output(
        generated_files=generated_files,
        conftest_path=conftest_path,
        total_tests_written=total,
    )
