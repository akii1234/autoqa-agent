"""
tests/unit/test_ss3_quality.py
================================
Unit tests for agents/agent2/subsystems/ss3_quality.py

Run: pytest tests/unit/test_ss3_quality.py -v
"""

from __future__ import annotations

import ast

import pytest

from agents.agent2.subsystems import ss3_quality
from agents.agent2.subsystems.ss3_quality import (
    _compute_complexity,
    _detect_bare_excepts,
    _detect_dead_code,
    _detect_fstring_sql,
    _detect_missing_docstrings,
    _detect_missing_type_hints,
    _extract_source_from_patch,
    _path_to_module_name,
)
from core.contracts import CodeQuality


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

def _parse(source: str) -> ast.AST:
    return ast.parse(source)


def _patch_from_source(source: str) -> str:
    """Wrap source lines as '+' additions in a minimal patch."""
    lines = ["@@ -0,0 +1,{} @@".format(len(source.splitlines()))]
    lines += ["+" + line for line in source.splitlines()]
    return "\n".join(lines)


def _make_git_raw(
    python_files: list[str] | None = None,
    diff_files: list[dict] | None = None,
) -> dict:
    return {
        "python_files_changed": python_files or [],
        "diff_files": diff_files or [],
    }


def _diff_entry(filename: str, patch: str) -> dict:
    return {"filename": filename, "patch": patch, "additions": 1, "deletions": 0}


# ---------------------------------------------------------------------------
# _extract_source_from_patch (covered fully in test_ss1; just smoke test here)
# ---------------------------------------------------------------------------

class TestExtractSourceFromPatch:
    def test_additions_stripped(self):
        patch = "+import os\n+x = 1\n"
        source = _extract_source_from_patch(patch)
        assert "import os" in source
        assert "x = 1" in source

    def test_deleted_lines_excluded(self):
        patch = "-old = 1\n+new = 2\n"
        source = _extract_source_from_patch(patch)
        assert "old" not in source
        assert "new" in source


# ---------------------------------------------------------------------------
# _path_to_module_name
# ---------------------------------------------------------------------------

class TestPathToModuleName:
    def test_regular(self):
        assert _path_to_module_name("src/pkg/mod.py") == "src.pkg.mod"

    def test_init(self):
        assert _path_to_module_name("pkg/__init__.py") == "pkg"


# ---------------------------------------------------------------------------
# _compute_complexity
# ---------------------------------------------------------------------------

class TestComputeComplexity:
    def test_simple_function_low_complexity(self):
        source = "def add(a, b):\n    return a + b\n"
        entries = _compute_complexity(source, "mymod")
        assert len(entries) == 1
        e = entries[0]
        assert e.function_name == "add"
        assert e.module_name == "mymod"
        assert e.cyclomatic_complexity == 1
        assert e.is_priority is False

    def test_complex_function_flagged(self):
        # Build a function with many branches to exceed CC threshold (> 10)
        branches = "\n".join(
            f"    if x == {i}:\n        return {i}" for i in range(15)
        )
        source = f"def complex_func(x):\n{branches}\n    return -1\n"
        entries = _compute_complexity(source, "mymod")
        assert len(entries) >= 1
        # At least one entry should be flagged as priority
        assert any(e.is_priority for e in entries)

    def test_empty_source(self):
        entries = _compute_complexity("", "mymod")
        assert entries == []

    def test_syntax_error_returns_empty(self):
        entries = _compute_complexity("def broken(:\n    pass", "mymod")
        assert entries == []

    def test_multiple_functions(self):
        source = "def foo():\n    return 1\n\ndef bar():\n    return 2\n"
        entries = _compute_complexity(source, "mymod")
        names = {e.function_name for e in entries}
        assert "foo" in names
        assert "bar" in names


# ---------------------------------------------------------------------------
# _detect_bare_excepts
# ---------------------------------------------------------------------------

class TestDetectBareExcepts:
    def test_bare_except_detected(self):
        source = "try:\n    x = 1\nexcept:\n    pass\n"
        tree = _parse(source)
        patterns = _detect_bare_excepts(tree, "mymod")
        assert len(patterns) == 1
        assert patterns[0].pattern_type == "bare_except"
        assert patterns[0].module_name == "mymod"
        assert patterns[0].is_halting is False

    def test_typed_except_not_detected(self):
        source = "try:\n    x = 1\nexcept ValueError:\n    pass\n"
        tree = _parse(source)
        patterns = _detect_bare_excepts(tree, "mymod")
        assert patterns == []

    def test_multiple_bare_excepts(self):
        source = (
            "try:\n    x = 1\nexcept:\n    pass\n"
            "try:\n    y = 2\nexcept:\n    pass\n"
        )
        tree = _parse(source)
        patterns = _detect_bare_excepts(tree, "mymod")
        assert len(patterns) == 2

    def test_no_except(self):
        source = "x = 1\n"
        tree = _parse(source)
        assert _detect_bare_excepts(tree, "mymod") == []


# ---------------------------------------------------------------------------
# _detect_fstring_sql
# ---------------------------------------------------------------------------

class TestDetectFstringSql:
    def test_fstring_select_detected(self):
        source = 'query = f"SELECT * FROM users WHERE id = {user_id}"\n'
        patterns = _detect_fstring_sql(source, "mymod")
        assert len(patterns) >= 1
        assert patterns[0].pattern_type == "fstring_sql"
        assert patterns[0].is_halting is False

    def test_fstring_insert_detected(self):
        source = "q = f'INSERT INTO log VALUES ({val})'\n"
        patterns = _detect_fstring_sql(source, "mymod")
        assert len(patterns) >= 1

    def test_no_sql_not_detected(self):
        source = 'msg = f"Hello {name}"\n'
        patterns = _detect_fstring_sql(source, "mymod")
        assert patterns == []

    def test_plain_string_not_detected(self):
        source = 'query = "SELECT * FROM users WHERE id = ?"\n'
        patterns = _detect_fstring_sql(source, "mymod")
        assert patterns == []

    def test_line_number_correct(self):
        source = "x = 1\nq = f\"SELECT * FROM t WHERE id={x}\"\n"
        patterns = _detect_fstring_sql(source, "mymod")
        assert patterns[0].line_number == 2


# ---------------------------------------------------------------------------
# _detect_missing_docstrings
# ---------------------------------------------------------------------------

class TestDetectMissingDocstrings:
    def test_function_without_docstring_flagged(self):
        source = "def foo():\n    return 1\n"
        tree = _parse(source)
        missing = _detect_missing_docstrings(tree, "mymod")
        assert "mymod.foo" in missing

    def test_function_with_docstring_not_flagged(self):
        source = 'def foo():\n    """Does something."""\n    return 1\n'
        tree = _parse(source)
        missing = _detect_missing_docstrings(tree, "mymod")
        assert "mymod.foo" not in missing

    def test_async_function_without_docstring_flagged(self):
        source = "async def bar():\n    pass\n"
        tree = _parse(source)
        missing = _detect_missing_docstrings(tree, "mymod")
        assert "mymod.bar" in missing

    def test_no_functions_returns_empty(self):
        source = "x = 1\n"
        tree = _parse(source)
        assert _detect_missing_docstrings(tree, "mymod") == []

    def test_multiple_mixed(self):
        source = (
            'def documented():\n    """Has docstring."""\n    pass\n'
            "def undocumented():\n    pass\n"
        )
        tree = _parse(source)
        missing = _detect_missing_docstrings(tree, "mymod")
        assert "mymod.documented" not in missing
        assert "mymod.undocumented" in missing


# ---------------------------------------------------------------------------
# _detect_missing_type_hints
# ---------------------------------------------------------------------------

class TestDetectMissingTypeHints:
    def test_fully_typed_function_not_flagged(self):
        source = "def add(a: int, b: int) -> int:\n    return a + b\n"
        tree = _parse(source)
        missing = _detect_missing_type_hints(tree, "mymod")
        assert "mymod.add" not in missing

    def test_missing_return_annotation_flagged(self):
        source = "def add(a: int, b: int):\n    return a + b\n"
        tree = _parse(source)
        missing = _detect_missing_type_hints(tree, "mymod")
        assert "mymod.add" in missing

    def test_missing_arg_annotation_flagged(self):
        source = "def add(a, b: int) -> int:\n    return a + b\n"
        tree = _parse(source)
        missing = _detect_missing_type_hints(tree, "mymod")
        assert "mymod.add" in missing

    def test_self_and_cls_excluded_from_annotation_check(self):
        source = "class Foo:\n    def method(self, x: int) -> int:\n        return x\n"
        tree = _parse(source)
        missing = _detect_missing_type_hints(tree, "mymod")
        assert "mymod.method" not in missing

    def test_untyped_function_flagged(self):
        source = "def foo(x):\n    pass\n"
        tree = _parse(source)
        missing = _detect_missing_type_hints(tree, "mymod")
        assert "mymod.foo" in missing


# ---------------------------------------------------------------------------
# _detect_dead_code
# ---------------------------------------------------------------------------

class TestDetectDeadCode:
    def test_called_function_not_dead(self):
        source = "def helper():\n    return 1\n\ndef main():\n    return helper()\n"
        tree = _parse(source)
        dead = _detect_dead_code(tree, "mymod")
        assert "mymod.helper" not in dead

    def test_uncalled_function_is_dead(self):
        source = "def unused():\n    return 1\n\nx = 1\n"
        tree = _parse(source)
        dead = _detect_dead_code(tree, "mymod")
        assert "mymod.unused" in dead

    def test_method_call_not_dead(self):
        source = "def process():\n    return 1\n\nobj.process()\n"
        tree = _parse(source)
        dead = _detect_dead_code(tree, "mymod")
        # obj.process() → the attribute 'process' is in called set
        assert "mymod.process" not in dead

    def test_no_functions_returns_empty(self):
        source = "x = 1\n"
        tree = _parse(source)
        assert _detect_dead_code(tree, "mymod") == []

    def test_multiple_unused_functions(self):
        source = "def a():\n    pass\n\ndef b():\n    pass\n\nx = 1\n"
        tree = _parse(source)
        dead = _detect_dead_code(tree, "mymod")
        assert "mymod.a" in dead
        assert "mymod.b" in dead

    def test_dead_code_sorted(self):
        source = "def z():\n    pass\n\ndef a():\n    pass\n"
        tree = _parse(source)
        dead = _detect_dead_code(tree, "mymod")
        assert dead == sorted(dead)


# ---------------------------------------------------------------------------
# run() — integration tests with synthetic git_raw
# ---------------------------------------------------------------------------

class TestRunIntegration:
    @pytest.mark.asyncio
    async def test_empty_input_returns_empty_quality(self):
        raw = _make_git_raw()
        result = await ss3_quality.run(raw)
        assert isinstance(result, CodeQuality)
        assert result.complexity_scores == []
        assert result.unsafe_patterns == []
        assert result.missing_docstrings == []
        assert result.missing_type_hints == []
        assert result.dead_code_paths == []
        assert result.has_hardcoded_secret is False

    @pytest.mark.asyncio
    async def test_missing_patch_skipped(self):
        raw = _make_git_raw(
            python_files=["mymod.py"],
            diff_files=[],  # no patch
        )
        result = await ss3_quality.run(raw)
        assert result.complexity_scores == []

    @pytest.mark.asyncio
    async def test_complexity_computed_for_changed_files(self):
        source = "def simple(x):\n    return x + 1\n"
        raw = _make_git_raw(
            python_files=["mymod.py"],
            diff_files=[_diff_entry("mymod.py", _patch_from_source(source))],
        )
        result = await ss3_quality.run(raw)
        assert len(result.complexity_scores) >= 1
        assert result.complexity_scores[0].module_name == "mymod"

    @pytest.mark.asyncio
    async def test_bare_except_detected_in_run(self):
        source = "def risky():\n    try:\n        x = 1\n    except:\n        pass\n"
        raw = _make_git_raw(
            python_files=["risky.py"],
            diff_files=[_diff_entry("risky.py", _patch_from_source(source))],
        )
        result = await ss3_quality.run(raw)
        bare = [p for p in result.unsafe_patterns if p.pattern_type == "bare_except"]
        assert len(bare) >= 1

    @pytest.mark.asyncio
    async def test_fstring_sql_detected_in_run(self):
        source = 'query = f"SELECT * FROM tx WHERE id={user_id}"\n'
        raw = _make_git_raw(
            python_files=["repo.py"],
            diff_files=[_diff_entry("repo.py", _patch_from_source(source))],
        )
        result = await ss3_quality.run(raw)
        sql = [p for p in result.unsafe_patterns if p.pattern_type == "fstring_sql"]
        assert len(sql) >= 1

    @pytest.mark.asyncio
    async def test_missing_docstrings_in_run(self):
        source = "def no_doc():\n    return 1\n"
        raw = _make_git_raw(
            python_files=["mymod.py"],
            diff_files=[_diff_entry("mymod.py", _patch_from_source(source))],
        )
        result = await ss3_quality.run(raw)
        assert "mymod.no_doc" in result.missing_docstrings

    @pytest.mark.asyncio
    async def test_missing_type_hints_in_run(self):
        source = "def no_hints(x):\n    return x\n"
        raw = _make_git_raw(
            python_files=["mymod.py"],
            diff_files=[_diff_entry("mymod.py", _patch_from_source(source))],
        )
        result = await ss3_quality.run(raw)
        assert "mymod.no_hints" in result.missing_type_hints

    @pytest.mark.asyncio
    async def test_dead_code_in_run(self):
        source = "def unused():\n    return 1\n\nx = 2\n"
        raw = _make_git_raw(
            python_files=["mymod.py"],
            diff_files=[_diff_entry("mymod.py", _patch_from_source(source))],
        )
        result = await ss3_quality.run(raw)
        assert "mymod.unused" in result.dead_code_paths

    @pytest.mark.asyncio
    async def test_syntax_error_skipped_gracefully(self):
        bad = "def broken(:\n    pass\n"
        raw = _make_git_raw(
            python_files=["bad.py"],
            diff_files=[_diff_entry("bad.py", _patch_from_source(bad))],
        )
        result = await ss3_quality.run(raw)
        assert result.complexity_scores == []
        assert result.unsafe_patterns == []

    @pytest.mark.asyncio
    async def test_has_hardcoded_secret_false_when_none(self):
        source = "x = 1\n"
        raw = _make_git_raw(
            python_files=["safe.py"],
            diff_files=[_diff_entry("safe.py", _patch_from_source(source))],
        )
        result = await ss3_quality.run(raw)
        assert result.has_hardcoded_secret is False

    @pytest.mark.asyncio
    async def test_multiple_files_all_analysed(self):
        source_a = "def foo():\n    return 1\n"
        source_b = "def bar():\n    return 2\n"
        raw = _make_git_raw(
            python_files=["a.py", "b.py"],
            diff_files=[
                _diff_entry("a.py", _patch_from_source(source_a)),
                _diff_entry("b.py", _patch_from_source(source_b)),
            ],
        )
        result = await ss3_quality.run(raw)
        module_names = {e.module_name for e in result.complexity_scores}
        assert "a" in module_names
        assert "b" in module_names

    @pytest.mark.asyncio
    async def test_outputs_are_sorted(self):
        source = (
            "def z_func():\n    return 1\n\n"
            "def a_func():\n    return 2\n\n"
        )
        raw = _make_git_raw(
            python_files=["mymod.py"],
            diff_files=[_diff_entry("mymod.py", _patch_from_source(source))],
        )
        result = await ss3_quality.run(raw)
        assert result.missing_docstrings == sorted(result.missing_docstrings)
        assert result.missing_type_hints == sorted(result.missing_type_hints)
        assert result.dead_code_paths == sorted(result.dead_code_paths)

    @pytest.mark.asyncio
    async def test_uncovered_paths_empty(self):
        # Coverage analysis requires .coverage file — always returns empty
        source = "x = 1\n"
        raw = _make_git_raw(
            python_files=["mymod.py"],
            diff_files=[_diff_entry("mymod.py", _patch_from_source(source))],
        )
        result = await ss3_quality.run(raw)
        assert result.uncovered_paths == []
