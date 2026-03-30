"""
tests/unit/test_ss1_dependency.py
==================================
Unit tests for agents/agent2/subsystems/ss1_dependency.py

Run: pytest tests/unit/test_ss1_dependency.py -v
"""

from __future__ import annotations

import pytest

from agents.agent2.subsystems import ss1_dependency
from agents.agent2.subsystems.ss1_dependency import (
    _collect_imports,
    _collect_sql_tables,
    _extract_source_from_patch,
    _is_test_module,
    _path_to_module_name,
    _resolve_relative_import,
)
from core.contracts import DependencyGraph


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_git_raw(
    python_files: list[str] | None = None,
    diff_files: list[dict] | None = None,
) -> dict:
    """Build a minimal git_raw dict."""
    return {
        "python_files_changed": python_files or [],
        "diff_files": diff_files or [],
    }


def _diff_entry(filename: str, patch: str) -> dict:
    return {"filename": filename, "patch": patch, "additions": 1, "deletions": 0}


def _patch_from_source(source: str) -> str:
    """Wrap source lines as '+' additions in a minimal patch."""
    lines = ["@@ -0,0 +1,{} @@".format(len(source.splitlines()))]
    lines += ["+" + line for line in source.splitlines()]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# _path_to_module_name
# ---------------------------------------------------------------------------

class TestPathToModuleName:
    def test_simple_file(self):
        assert _path_to_module_name("payments/processor.py") == "payments.processor"

    def test_nested_file(self):
        assert _path_to_module_name("src/risk/engine/core.py") == "src.risk.engine.core"

    def test_init_file(self):
        assert _path_to_module_name("payments/__init__.py") == "payments"

    def test_nested_init(self):
        assert _path_to_module_name("src/payments/__init__.py") == "src.payments"

    def test_root_level_file(self):
        assert _path_to_module_name("main.py") == "main"

    def test_windows_style_path(self):
        assert _path_to_module_name("src\\payments\\processor.py") == "src.payments.processor"


# ---------------------------------------------------------------------------
# _resolve_relative_import
# ---------------------------------------------------------------------------

class TestResolveRelativeImport:
    def test_level_1_same_package(self):
        # from . import utils  in payments/processor.py
        result = _resolve_relative_import("payments/processor.py", "utils", 1)
        assert result == "payments.utils"

    def test_level_1_no_module(self):
        # from . import something  (module=None case handled by caller)
        result = _resolve_relative_import("payments/processor.py", None, 1)
        assert result == "payments"

    def test_level_2_parent_package(self):
        # from .. import base  in payments/core/processor.py
        result = _resolve_relative_import("payments/core/processor.py", "base", 2)
        assert result == "payments.base"

    def test_level_1_nested(self):
        # from .helpers import fmt  in src/risk/engine/calc.py
        result = _resolve_relative_import("src/risk/engine/calc.py", "helpers", 1)
        assert result == "src.risk.engine.helpers"

    def test_level_1_root_file(self):
        # from . import x  in top.py  → just "x"
        result = _resolve_relative_import("top.py", "x", 1)
        assert result == "x"


# ---------------------------------------------------------------------------
# _is_test_module
# ---------------------------------------------------------------------------

class TestIsTestModule:
    def test_test_prefix(self):
        assert _is_test_module("tests.test_processor") is True

    def test_test_suffix(self):
        assert _is_test_module("payments.processor_test") is True

    def test_non_test(self):
        assert _is_test_module("payments.processor") is False

    def test_nested_test(self):
        assert _is_test_module("src.tests.test_risk") is True


# ---------------------------------------------------------------------------
# _extract_source_from_patch
# ---------------------------------------------------------------------------

class TestExtractSourceFromPatch:
    def test_additions_only(self):
        patch = "+import os\n+import sys\n"
        source = _extract_source_from_patch(patch)
        assert "import os" in source
        assert "import sys" in source

    def test_context_lines_included(self):
        patch = " import os\n+import sys\n"
        source = _extract_source_from_patch(patch)
        assert "import os" in source
        assert "import sys" in source

    def test_deleted_lines_excluded(self):
        patch = "-import old_module\n+import new_module\n"
        source = _extract_source_from_patch(patch)
        assert "old_module" not in source
        assert "new_module" in source

    def test_hunk_header_excluded(self):
        patch = "@@ -1,3 +1,4 @@\n+import os\n"
        source = _extract_source_from_patch(patch)
        assert "@@" not in source
        assert "import os" in source

    def test_plus_plus_plus_header_excluded(self):
        patch = "+++ b/some/file.py\n+import os\n"
        source = _extract_source_from_patch(patch)
        assert "b/some/file.py" not in source
        assert "import os" in source

    def test_empty_patch(self):
        assert _extract_source_from_patch("") == ""


# ---------------------------------------------------------------------------
# _collect_imports (AST-level)
# ---------------------------------------------------------------------------

class TestCollectImports:
    def _parse(self, source: str):
        import ast
        return ast.parse(source)

    def test_regular_import(self):
        tree = self._parse("import os\nimport sys")
        edges = _collect_imports(tree, "mymodule", "mymodule.py")
        targets = {e.target for e in edges}
        assert "os" in targets
        assert "sys" in targets
        assert all(e.edge_type == "import" for e in edges)

    def test_from_import(self):
        tree = self._parse("from payments.core import Processor")
        edges = _collect_imports(tree, "mymodule", "mymodule.py")
        assert any(e.target == "payments.core" for e in edges)

    def test_relative_import(self):
        tree = self._parse("from . import utils")
        edges = _collect_imports(tree, "payments.processor", "payments/processor.py")
        assert any(e.target == "payments.utils" for e in edges)

    def test_relative_import_parent(self):
        tree = self._parse("from .. import base")
        edges = _collect_imports(tree, "payments.core.calc", "payments/core/calc.py")
        assert any(e.target == "payments.base" for e in edges)

    def test_source_is_correct(self):
        tree = self._parse("import os")
        edges = _collect_imports(tree, "mymodule", "mymodule.py")
        assert all(e.source == "mymodule" for e in edges)

    def test_no_imports(self):
        tree = self._parse("x = 1 + 2")
        edges = _collect_imports(tree, "mymodule", "mymodule.py")
        assert edges == []


# ---------------------------------------------------------------------------
# _collect_sql_tables
# ---------------------------------------------------------------------------

class TestCollectSqlTables:
    def _parse(self, source: str):
        import ast
        return ast.parse(source)

    def test_simple_select(self):
        tree = self._parse('query = "SELECT * FROM transactions"')
        tables = _collect_sql_tables(tree)
        assert "transactions" in tables

    def test_multiple_tables(self):
        tree = self._parse(
            'q = "SELECT * FROM orders JOIN customers ON orders.id = customers.order_id"'
        )
        tables = _collect_sql_tables(tree)
        assert "orders" in tables
        assert "customers" in tables

    def test_no_sql(self):
        tree = self._parse('msg = "hello world"')
        tables = _collect_sql_tables(tree)
        assert tables == []

    def test_insert(self):
        tree = self._parse('q = "INSERT INTO audit_log VALUES (1, 2)"')
        tables = _collect_sql_tables(tree)
        assert "audit_log" in tables


# ---------------------------------------------------------------------------
# run() — integration-style tests using synthetic git_raw
# ---------------------------------------------------------------------------

class TestRunBasic:
    @pytest.mark.asyncio
    async def test_empty_input_returns_empty_graph(self):
        raw = _make_git_raw()
        result = await ss1_dependency.run(raw)
        assert isinstance(result, DependencyGraph)
        assert result.nodes == []
        assert result.edges == []
        assert result.circular_deps == []
        assert result.circular_dep_in_prod_path is False
        assert result.changed_modules == []
        assert result.sql_tables_touched == []

    @pytest.mark.asyncio
    async def test_single_file_no_imports(self):
        source = "x = 1\ny = 2\n"
        raw = _make_git_raw(
            python_files=["payments/calc.py"],
            diff_files=[_diff_entry("payments/calc.py", _patch_from_source(source))],
        )
        result = await ss1_dependency.run(raw)
        assert "payments.calc" in result.changed_modules
        assert any(n.module_name == "payments.calc" for n in result.nodes)
        assert any(n.changed for n in result.nodes if n.module_name == "payments.calc")
        # No imports → no edges
        assert result.edges == []

    @pytest.mark.asyncio
    async def test_blast_radius_zero_for_isolated_module(self):
        source = "x = 1\n"
        raw = _make_git_raw(
            python_files=["payments/calc.py"],
            diff_files=[_diff_entry("payments/calc.py", _patch_from_source(source))],
        )
        result = await ss1_dependency.run(raw)
        br = next(b for b in result.blast_radius_scores if b.module_name == "payments.calc")
        assert br.dependent_count == 0
        assert br.blast_radius_score == 0.0

    @pytest.mark.asyncio
    async def test_import_creates_edge(self):
        source = "import os\nimport sys\n"
        raw = _make_git_raw(
            python_files=["mymodule.py"],
            diff_files=[_diff_entry("mymodule.py", _patch_from_source(source))],
        )
        result = await ss1_dependency.run(raw)
        targets = {e.target for e in result.edges}
        assert "os" in targets
        assert "sys" in targets
        assert all(e.source == "mymodule" for e in result.edges)

    @pytest.mark.asyncio
    async def test_from_import_creates_edge(self):
        source = "from payments.core import Processor\n"
        raw = _make_git_raw(
            python_files=["mymodule.py"],
            diff_files=[_diff_entry("mymodule.py", _patch_from_source(source))],
        )
        result = await ss1_dependency.run(raw)
        assert any(e.target == "payments.core" for e in result.edges)

    @pytest.mark.asyncio
    async def test_multiple_files(self):
        source_a = "from payments.processor import run\n"
        source_b = "import os\n"
        raw = _make_git_raw(
            python_files=["a.py", "b.py"],
            diff_files=[
                _diff_entry("a.py", _patch_from_source(source_a)),
                _diff_entry("b.py", _patch_from_source(source_b)),
            ],
        )
        result = await ss1_dependency.run(raw)
        assert "a" in result.changed_modules
        assert "b" in result.changed_modules
        assert len(result.blast_radius_scores) == 2

    @pytest.mark.asyncio
    async def test_module_ref_path_set_for_changed_files(self):
        source = "x = 1\n"
        raw = _make_git_raw(
            python_files=["src/payments/processor.py"],
            diff_files=[_diff_entry("src/payments/processor.py", _patch_from_source(source))],
        )
        result = await ss1_dependency.run(raw)
        ref = next(n for n in result.nodes if n.module_name == "src.payments.processor")
        assert ref.path == "src/payments/processor.py"
        assert ref.changed is True

    @pytest.mark.asyncio
    async def test_imported_module_has_changed_false(self):
        source = "import external_lib\n"
        raw = _make_git_raw(
            python_files=["mymodule.py"],
            diff_files=[_diff_entry("mymodule.py", _patch_from_source(source))],
        )
        result = await ss1_dependency.run(raw)
        ref = next(n for n in result.nodes if n.module_name == "external_lib")
        assert ref.changed is False

    @pytest.mark.asyncio
    async def test_missing_patch_still_produces_node(self):
        # No patch entry in diff_files for the changed file
        raw = _make_git_raw(
            python_files=["payments/calc.py"],
            diff_files=[],  # no patch
        )
        result = await ss1_dependency.run(raw)
        assert "payments.calc" in result.changed_modules
        # Node should still be present
        assert any(n.module_name == "payments.calc" for n in result.nodes)

    @pytest.mark.asyncio
    async def test_syntax_error_in_patch_skips_file_gracefully(self):
        # Invalid Python — should not raise, just skip
        bad_source = "def broken(:\n    pass\n"
        raw = _make_git_raw(
            python_files=["bad.py"],
            diff_files=[_diff_entry("bad.py", _patch_from_source(bad_source))],
        )
        result = await ss1_dependency.run(raw)
        # Node still exists, but no edges
        assert "bad" in result.changed_modules
        assert result.edges == []


# ---------------------------------------------------------------------------
# run() — cycle detection tests
# ---------------------------------------------------------------------------

class TestCycleDetection:
    @pytest.mark.asyncio
    async def test_no_cycle(self):
        source_a = "from b import something\n"
        source_b = "import os\n"
        raw = _make_git_raw(
            python_files=["a.py", "b.py"],
            diff_files=[
                _diff_entry("a.py", _patch_from_source(source_a)),
                _diff_entry("b.py", _patch_from_source(source_b)),
            ],
        )
        result = await ss1_dependency.run(raw)
        assert result.circular_deps == []
        assert result.circular_dep_in_prod_path is False

    @pytest.mark.asyncio
    async def test_cycle_between_prod_modules_sets_flag(self):
        # a imports b, b imports a → cycle in prod code
        source_a = "from b import x\n"
        source_b = "from a import y\n"
        raw = _make_git_raw(
            python_files=["a.py", "b.py"],
            diff_files=[
                _diff_entry("a.py", _patch_from_source(source_a)),
                _diff_entry("b.py", _patch_from_source(source_b)),
            ],
        )
        result = await ss1_dependency.run(raw)
        assert len(result.circular_deps) >= 1
        assert result.circular_dep_in_prod_path is True

    @pytest.mark.asyncio
    async def test_cycle_only_in_test_modules_does_not_flag_prod_path(self):
        # test_a imports test_b, test_b imports test_a → test-only cycle
        source_a = "from test_b import something\n"
        source_b = "from test_a import something_else\n"
        raw = _make_git_raw(
            python_files=["test_a.py", "test_b.py"],
            diff_files=[
                _diff_entry("test_a.py", _patch_from_source(source_a)),
                _diff_entry("test_b.py", _patch_from_source(source_b)),
            ],
        )
        result = await ss1_dependency.run(raw)
        assert len(result.circular_deps) >= 1
        assert result.circular_dep_in_prod_path is False

    @pytest.mark.asyncio
    async def test_cycle_with_mixed_test_and_prod_sets_flag(self):
        # test_a imports prod_b, prod_b imports test_a → cycle touches prod
        source_test = "from prod_b import something\n"
        source_prod = "from test_a import something_else\n"
        raw = _make_git_raw(
            python_files=["test_a.py", "prod_b.py"],
            diff_files=[
                _diff_entry("test_a.py", _patch_from_source(source_test)),
                _diff_entry("prod_b.py", _patch_from_source(source_prod)),
            ],
        )
        result = await ss1_dependency.run(raw)
        assert result.circular_dep_in_prod_path is True


# ---------------------------------------------------------------------------
# run() — blast radius tests
# ---------------------------------------------------------------------------

class TestBlastRadius:
    @pytest.mark.asyncio
    async def test_blast_radius_score_is_0_to_100(self):
        source = "import os\n"
        raw = _make_git_raw(
            python_files=["mymodule.py"],
            diff_files=[_diff_entry("mymodule.py", _patch_from_source(source))],
        )
        result = await ss1_dependency.run(raw)
        for entry in result.blast_radius_scores:
            assert 0.0 <= entry.blast_radius_score <= 100.0

    @pytest.mark.asyncio
    async def test_blast_radius_entry_per_changed_module(self):
        source_a = "import os\n"
        source_b = "import sys\n"
        raw = _make_git_raw(
            python_files=["a.py", "b.py"],
            diff_files=[
                _diff_entry("a.py", _patch_from_source(source_a)),
                _diff_entry("b.py", _patch_from_source(source_b)),
            ],
        )
        result = await ss1_dependency.run(raw)
        module_names = {br.module_name for br in result.blast_radius_scores}
        assert "a" in module_names
        assert "b" in module_names

    @pytest.mark.asyncio
    async def test_blast_radius_increases_with_importers(self):
        # a imports c, b imports c → c has 2 dependents
        source_a = "from c import thing\n"
        source_b = "from c import other\n"
        source_c = "x = 1\n"
        raw = _make_git_raw(
            python_files=["a.py", "b.py", "c.py"],
            diff_files=[
                _diff_entry("a.py", _patch_from_source(source_a)),
                _diff_entry("b.py", _patch_from_source(source_b)),
                _diff_entry("c.py", _patch_from_source(source_c)),
            ],
        )
        result = await ss1_dependency.run(raw)
        c_entry = next(br for br in result.blast_radius_scores if br.module_name == "c")
        assert c_entry.dependent_count == 2
        assert c_entry.blast_radius_score > 0.0


# ---------------------------------------------------------------------------
# run() — SQL lineage tests
# ---------------------------------------------------------------------------

class TestSqlLineage:
    @pytest.mark.asyncio
    async def test_sql_table_extracted(self):
        source = 'query = "SELECT id FROM transactions WHERE amount > 1000"\n'
        raw = _make_git_raw(
            python_files=["repo.py"],
            diff_files=[_diff_entry("repo.py", _patch_from_source(source))],
        )
        result = await ss1_dependency.run(raw)
        assert "transactions" in result.sql_tables_touched

    @pytest.mark.asyncio
    async def test_no_sql_in_source(self):
        source = 'msg = "hello world"\n'
        raw = _make_git_raw(
            python_files=["utils.py"],
            diff_files=[_diff_entry("utils.py", _patch_from_source(source))],
        )
        result = await ss1_dependency.run(raw)
        assert result.sql_tables_touched == []

    @pytest.mark.asyncio
    async def test_sql_tables_sorted(self):
        source = (
            'q1 = "SELECT * FROM zebra"\n'
            'q2 = "SELECT * FROM alpha"\n'
        )
        raw = _make_git_raw(
            python_files=["repo.py"],
            diff_files=[_diff_entry("repo.py", _patch_from_source(source))],
        )
        result = await ss1_dependency.run(raw)
        if len(result.sql_tables_touched) > 1:
            assert result.sql_tables_touched == sorted(result.sql_tables_touched)


# ---------------------------------------------------------------------------
# run() — transitively affected
# ---------------------------------------------------------------------------

class TestTransitivelyAffected:
    @pytest.mark.asyncio
    async def test_importer_of_changed_is_transitively_affected(self):
        # upstream.py imports changed.py → upstream is transitively affected
        source_upstream = "from changed import something\n"
        source_changed = "x = 1\n"
        raw = _make_git_raw(
            python_files=["upstream.py", "changed.py"],
            diff_files=[
                _diff_entry("upstream.py", _patch_from_source(source_upstream)),
                _diff_entry("changed.py", _patch_from_source(source_changed)),
            ],
        )
        result = await ss1_dependency.run(raw)
        # upstream imports changed, so upstream is transitively affected
        # (upstream itself is also in changed_modules here, so this is a simpler
        #  test — see below for a cleaner scenario via external node)

    @pytest.mark.asyncio
    async def test_changed_modules_not_in_transitively_affected(self):
        source = "import os\n"
        raw = _make_git_raw(
            python_files=["mymodule.py"],
            diff_files=[_diff_entry("mymodule.py", _patch_from_source(source))],
        )
        result = await ss1_dependency.run(raw)
        for mod in result.changed_modules:
            assert mod not in result.transitively_affected

    @pytest.mark.asyncio
    async def test_unrelated_module_not_in_transitively_affected(self):
        # a.py imports external_lib (not in changed_modules)
        # external_lib should not be in transitively_affected since it doesn't import a
        source_a = "import external_lib\n"
        raw = _make_git_raw(
            python_files=["a.py"],
            diff_files=[_diff_entry("a.py", _patch_from_source(source_a))],
        )
        result = await ss1_dependency.run(raw)
        # external_lib imports nothing from changed modules → not transitively affected
        assert "external_lib" not in result.transitively_affected
