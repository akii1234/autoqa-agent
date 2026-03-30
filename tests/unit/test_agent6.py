"""
tests/unit/test_agent6.py
=========================
Unit tests for agents/agent6/__init__.py — Test Writer.

Uses tmp_path to avoid writing to the real tests/autoqa/ directory.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from agents.agent6 import (
    _CONFTEST_FIXTURES,
    _ensure_conftest,
    _generate_file_content,
    _group_test_cases,
    _is_parametrize,
    _module_to_filename,
    _requires_mock_to_fixtures,
    run,
)
from core.contracts import (
    Agent5Output,
    DomainEdgeCase,
    RegulatoryTag,
    TestCase,
    TestCaseType,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

def _make_tc(
    test_id:       str   = "tc_001",
    module_name:   str   = "payments.processor",
    function_name: str   = "process_payment",
    test_type:     TestCaseType = TestCaseType.HAPPY_PATH,
    inputs:        dict  | None = None,
    requires_mock: list  | None = None,
    source_ac:     str   | None = "AC: Payment must succeed",
    source_gap:    str   | None = None,
    risk_score:    float = 75.0,
    pattern_id:    str   | None = None,
) -> TestCase:
    return TestCase(
        test_id=test_id,
        module_name=module_name,
        function_name=function_name,
        test_type=test_type,
        description=f"Test {test_id}",
        preconditions=[],
        inputs=inputs or {},
        expected_outcome="see test",
        source_ac=source_ac,
        source_gap=source_gap,
        risk_score=risk_score,
        regulatory_tags=[],
        requires_mock=requires_mock or [],
        pattern_id=pattern_id,
    )


def _make_agent5(test_cases: list[TestCase]) -> Agent5Output:
    return Agent5Output(
        edge_cases=[],
        tags_triggered=[],
        merged_test_cases=test_cases,
    )


# ---------------------------------------------------------------------------
# _module_to_filename
# ---------------------------------------------------------------------------

class TestModuleToFilename:
    def test_dotted_module(self):
        assert _module_to_filename("payments.processor") == "test_payments_processor.py"

    def test_slash_module(self):
        assert _module_to_filename("src/payments/utils") == "test_src_payments_utils.py"

    def test_uppercase_lowercased(self):
        assert _module_to_filename("Payments.Processor") == "test_payments_processor.py"

    def test_simple_name(self):
        assert _module_to_filename("utils") == "test_utils.py"


# ---------------------------------------------------------------------------
# _requires_mock_to_fixtures
# ---------------------------------------------------------------------------

class TestRequiresMockToFixtures:
    def test_kinesis_mapped(self):
        assert _requires_mock_to_fixtures(["kinesis_client"]) == ["mock_kinesis_client"]

    def test_lambda_mapped(self):
        assert _requires_mock_to_fixtures(["lambda"]) == ["mock_lambda_client"]

    def test_rds_mapped(self):
        assert _requires_mock_to_fixtures(["rds"]) == ["mock_db_session"]

    def test_db_session_mapped(self):
        assert _requires_mock_to_fixtures(["db_session"]) == ["mock_db_session"]

    def test_audit_logger_mapped(self):
        assert _requires_mock_to_fixtures(["audit_logger"]) == ["mock_audit_logger"]

    def test_unknown_dep_ignored(self):
        assert _requires_mock_to_fixtures(["some_unknown_dep"]) == []

    def test_deduplication(self):
        result = _requires_mock_to_fixtures(["kinesis", "kinesis_client"])
        assert result == ["mock_kinesis_client"]

    def test_multiple_distinct(self):
        result = _requires_mock_to_fixtures(["kinesis", "rds"])
        assert set(result) == {"mock_kinesis_client", "mock_db_session"}


# ---------------------------------------------------------------------------
# _is_parametrize
# ---------------------------------------------------------------------------

class TestIsParametrize:
    def test_boundary_type_is_parametrize(self):
        tc = _make_tc(test_type=TestCaseType.BOUNDARY)
        assert _is_parametrize(tc) is True

    def test_scenario_in_inputs_is_parametrize(self):
        tc = _make_tc(test_type=TestCaseType.NEGATIVE, inputs={"scenario": "edge_case"})
        assert _is_parametrize(tc) is True

    def test_happy_path_is_not_parametrize(self):
        tc = _make_tc(test_type=TestCaseType.HAPPY_PATH, inputs={"amount": 100})
        assert _is_parametrize(tc) is False

    def test_negative_without_scenario_is_not_parametrize(self):
        tc = _make_tc(test_type=TestCaseType.NEGATIVE, inputs={"token": "bad"})
        assert _is_parametrize(tc) is False


# ---------------------------------------------------------------------------
# _group_test_cases
# ---------------------------------------------------------------------------

class TestGroupTestCases:
    def test_boundary_siblings_grouped(self):
        tcs = [
            _make_tc("t1", test_type=TestCaseType.BOUNDARY, inputs={"scenario": "below"}, pattern_id="p1"),
            _make_tc("t2", test_type=TestCaseType.BOUNDARY, inputs={"scenario": "at"}, pattern_id="p1"),
            _make_tc("t3", test_type=TestCaseType.BOUNDARY, inputs={"scenario": "above"}, pattern_id="p1"),
        ]
        groups = _group_test_cases(tcs)
        assert len(groups) == 1
        assert len(groups[0]) == 3

    def test_non_parametrize_are_singletons(self):
        tcs = [
            _make_tc("t1", test_type=TestCaseType.HAPPY_PATH),
            _make_tc("t2", test_type=TestCaseType.NEGATIVE),
        ]
        groups = _group_test_cases(tcs)
        assert len(groups) == 2
        assert all(len(g) == 1 for g in groups)

    def test_different_patterns_not_grouped(self):
        tcs = [
            _make_tc("t1", test_type=TestCaseType.BOUNDARY, inputs={"scenario": "below"}, pattern_id="p1"),
            _make_tc("t2", test_type=TestCaseType.BOUNDARY, inputs={"scenario": "above"}, pattern_id="p2"),
        ]
        groups = _group_test_cases(tcs)
        assert len(groups) == 2

    def test_mixed_cases_separated(self):
        tcs = [
            _make_tc("t1", test_type=TestCaseType.BOUNDARY, inputs={"scenario": "x"}, pattern_id="p1"),
            _make_tc("t2", test_type=TestCaseType.HAPPY_PATH),
        ]
        groups = _group_test_cases(tcs)
        assert len(groups) == 2


# ---------------------------------------------------------------------------
# _generate_file_content
# ---------------------------------------------------------------------------

class TestGenerateFileContent:
    def test_header_contains_module_name(self):
        tc = _make_tc()
        content, _ = _generate_file_content("payments.processor", [tc], "run_001")
        assert "Module: payments.processor" in content

    def test_import_pytest_present(self):
        tc = _make_tc()
        content, _ = _generate_file_content("payments.processor", [tc], "run_001")
        assert "import pytest" in content

    def test_test_function_present(self):
        tc = _make_tc(function_name="do_thing", test_type=TestCaseType.HAPPY_PATH)
        content, _ = _generate_file_content("mod", [tc], "run_001")
        assert "def test_do_thing_happy_path" in content

    def test_sox_docstring_ac(self):
        tc = _make_tc(source_ac="AC: Payment must not exceed limit")
        content, _ = _generate_file_content("mod", [tc], "run_001")
        assert "AC: Payment must not exceed limit" in content

    def test_sox_docstring_gap_when_no_ac(self):
        tc = _make_tc(source_ac=None, source_gap="gap:missing_validation")
        content, _ = _generate_file_content("mod", [tc], "run_001")
        assert "Gap: gap:missing_validation" in content

    def test_sox_docstring_risk_score(self):
        tc = _make_tc(risk_score=88.5)
        content, _ = _generate_file_content("mod", [tc], "run_001")
        assert "Risk: 88.5" in content

    def test_parametrize_marker_for_boundary_group(self):
        tcs = [
            _make_tc("t1", test_type=TestCaseType.BOUNDARY, inputs={"scenario": "below"}, pattern_id="p"),
            _make_tc("t2", test_type=TestCaseType.BOUNDARY, inputs={"scenario": "above"}, pattern_id="p"),
        ]
        content, count = _generate_file_content("mod", tcs, "run_001")
        assert "@pytest.mark.parametrize" in content
        assert count == 1

    def test_test_count_for_singletons(self):
        tcs = [
            _make_tc("t1", test_type=TestCaseType.HAPPY_PATH),
            _make_tc("t2", test_type=TestCaseType.NEGATIVE),
        ]
        _, count = _generate_file_content("mod", tcs, "run_001")
        assert count == 2

    def test_fixture_in_function_signature(self):
        tc = _make_tc(requires_mock=["kinesis_client"])
        content, _ = _generate_file_content("mod", [tc], "run_001")
        assert "mock_kinesis_client" in content


# ---------------------------------------------------------------------------
# _ensure_conftest
# ---------------------------------------------------------------------------

class TestEnsureConftest:
    def test_creates_conftest_when_absent(self, tmp_path):
        conftest_path = tmp_path / "conftest.py"
        assert not conftest_path.exists()
        _ensure_conftest(tmp_path)
        assert conftest_path.exists()

    def test_conftest_has_four_fixtures(self, tmp_path):
        _ensure_conftest(tmp_path)
        content = (tmp_path / "conftest.py").read_text()
        for name in _CONFTEST_FIXTURES:
            assert f"def {name}" in content

    def test_existing_conftest_not_overwritten(self, tmp_path):
        conftest_path = tmp_path / "conftest.py"
        conftest_path.write_text("# my custom conftest\n\ndef mock_db_session(): ...\ndef mock_kinesis_client(): ...\ndef mock_lambda_client(): ...\ndef mock_audit_logger(): ...\n")
        _ensure_conftest(tmp_path)
        assert "# my custom conftest" in conftest_path.read_text()

    def test_missing_fixtures_appended(self, tmp_path):
        conftest_path = tmp_path / "conftest.py"
        conftest_path.write_text("# existing\ndef mock_db_session(): ...\n")
        _ensure_conftest(tmp_path)
        content = conftest_path.read_text()
        assert "def mock_kinesis_client" in content
        assert "def mock_lambda_client" in content
        assert "def mock_audit_logger" in content
        # Original not removed
        assert "# existing" in content


# ---------------------------------------------------------------------------
# run() — integration
# ---------------------------------------------------------------------------

class TestRun:
    def test_empty_test_cases_returns_empty_output(self, tmp_path):
        agent5 = _make_agent5([])
        result = asyncio.run(run(agent5, output_dir=tmp_path))
        assert result.generated_files == []
        assert result.total_tests_written == 0

    def test_conftest_created(self, tmp_path):
        agent5 = _make_agent5([_make_tc()])
        result = asyncio.run(run(agent5, output_dir=tmp_path))
        assert (tmp_path / "conftest.py").exists()
        assert "conftest.py" in result.conftest_path

    def test_one_file_per_module(self, tmp_path):
        tcs = [
            _make_tc("t1", module_name="mod.a"),
            _make_tc("t2", module_name="mod.b"),
        ]
        result = asyncio.run(run(_make_agent5(tcs), output_dir=tmp_path))
        assert len(result.generated_files) == 2
        filenames = {Path(f.file_path).name for f in result.generated_files}
        assert "test_mod_a.py" in filenames
        assert "test_mod_b.py" in filenames

    def test_files_actually_written_to_disk(self, tmp_path):
        tc = _make_tc(module_name="risk.scorer")
        asyncio.run(run(_make_agent5([tc]), output_dir=tmp_path))
        assert (tmp_path / "test_risk_scorer.py").exists()

    def test_total_tests_written_matches(self, tmp_path):
        tcs = [
            _make_tc("t1", module_name="mod", test_type=TestCaseType.HAPPY_PATH),
            _make_tc("t2", module_name="mod", test_type=TestCaseType.NEGATIVE),
        ]
        result = asyncio.run(run(_make_agent5(tcs), output_dir=tmp_path))
        assert result.total_tests_written == 2

    def test_output_dir_created_if_absent(self, tmp_path):
        nested = tmp_path / "deep" / "nested"
        assert not nested.exists()
        asyncio.run(run(_make_agent5([_make_tc()]), output_dir=nested))
        assert nested.exists()

    def test_generated_file_content_field_populated(self, tmp_path):
        tc = _make_tc()
        result = asyncio.run(run(_make_agent5([tc]), output_dir=tmp_path))
        assert result.generated_files[0].content != ""

    def test_module_under_test_recorded(self, tmp_path):
        tc = _make_tc(module_name="billing.invoices")
        result = asyncio.run(run(_make_agent5([tc]), output_dir=tmp_path))
        assert result.generated_files[0].module_under_test == "billing.invoices"
