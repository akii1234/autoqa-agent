"""
agents/agent2/subsystems/ss3_quality.py
=======================================
Sub-system 3 — Code Quality Analyser

Extracts quality signals from changed Python files.
No external HTTP calls — all analysis is local.

Input:  git_raw dict from GitFetcher
Output: CodeQuality (core/contracts.py)

Algorithm:
1. Reconstruct source for each changed .py file from patch '+' lines
2. radon cc_visit() → cyclomatic complexity per function
3. bandit subprocess on temp files → hardcoded secrets + other security patterns
4. AST: bare except detection (ExceptHandler with type=None)
5. Regex: f-string SQL injection risk patterns
6. AST: missing docstrings (FunctionDef/AsyncFunctionDef without leading Constant)
7. AST: missing type hints (args without annotation or missing return annotation)
8. AST: dead code (functions defined but never called in the same file)
"""

from __future__ import annotations

import ast
import json
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from config.settings import CC_PRIORITY_THRESHOLD, HALTING_BANDIT_CODES
from core.contracts import (
    CodeQuality,
    ComplexityEntry,
    UncoveredPath,
    UnsafePattern,
)

log = logging.getLogger(__name__)

# Regex patterns for unsafe SQL construction
# Matches f-string SQL: f"SELECT ...", f'INSERT ...', f"""UPDATE ..."""
_FSTRING_SQL_RE = re.compile(
    r'f["\'].*?\b(SELECT|INSERT|UPDATE|DELETE)\b',
    re.IGNORECASE,
)

# Matches %-format or .format() adjacent to SQL keywords
_FORMAT_SQL_RE = re.compile(
    r'\b(SELECT|INSERT|UPDATE|DELETE)\b[^"\']*?(%\s*\(|\.format\s*\()',
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Source extraction (reuses the same logic as ss1)
# ---------------------------------------------------------------------------

def _extract_source_from_patch(patch: str) -> str:
    """Reconstruct 'after' state from a unified diff patch."""
    lines: list[str] = []
    for line in patch.splitlines():
        if line.startswith("+++"):
            continue
        if line.startswith("+"):
            lines.append(line[1:])
        elif line.startswith(" "):
            lines.append(line[1:])
    return "\n".join(lines)


def _path_to_module_name(filepath: str) -> str:
    fp = filepath.replace("\\", "/")
    if fp.endswith("/__init__.py"):
        fp = fp[: -len("/__init__.py")]
    elif fp.endswith(".py"):
        fp = fp[:-3]
    return fp.replace("/", ".")


# ---------------------------------------------------------------------------
# Complexity (radon)
# ---------------------------------------------------------------------------

def _compute_complexity(
    source: str, module_name: str
) -> list[ComplexityEntry]:
    """Run radon cc_visit on source and return ComplexityEntry list."""
    try:
        from radon.complexity import cc_visit  # type: ignore[import]
    except ImportError:
        log.warning("radon not installed; skipping complexity analysis")
        return []

    try:
        results = cc_visit(source)
    except Exception as exc:
        log.debug("radon failed on %s: %s", module_name, exc)
        return []

    entries: list[ComplexityEntry] = []
    for block in results:
        entries.append(
            ComplexityEntry(
                module_name=module_name,
                function_name=block.name,
                cyclomatic_complexity=block.complexity,
                is_priority=block.complexity > CC_PRIORITY_THRESHOLD,
            )
        )
    return entries


# ---------------------------------------------------------------------------
# Security patterns (bandit subprocess)
# ---------------------------------------------------------------------------

def _run_bandit(source_files: dict[str, str]) -> list[dict]:
    """Write source files to a temp dir and run bandit, returning raw issue dicts."""
    if not source_files:
        return []

    if not shutil.which("bandit"):
        log.warning("bandit not installed; skipping security pattern scan")
        return []

    tmp_dir = Path(tempfile.mkdtemp(prefix="autoqa_scan_"))
    try:
        for filename, source in source_files.items():
            # Flatten the filename to avoid directory nesting issues
            safe_name = filename.replace("/", "__").replace("\\", "__")
            (tmp_dir / safe_name).write_text(source)

        result = subprocess.run(
            ["bandit", "-f", "json", "-r", str(tmp_dir)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        # bandit exits with 1 when issues found; that's normal
        raw = result.stdout.strip()
        if not raw:
            return []
        data = json.loads(raw)
        return data.get("results", [])
    except subprocess.TimeoutExpired:
        log.warning("bandit timed out; skipping security scan")
        return []
    except (json.JSONDecodeError, OSError) as exc:
        log.warning("bandit error: %s", exc)
        return []
    finally:
        # Clean up temp files
        import shutil as _shutil
        _shutil.rmtree(tmp_dir, ignore_errors=True)


def _bandit_issues_to_patterns(
    issues: list[dict], module_name_by_safe_filename: dict[str, str]
) -> list[UnsafePattern]:
    """Convert bandit issue dicts to UnsafePattern models."""
    patterns: list[UnsafePattern] = []
    for issue in issues:
        filename = Path(issue.get("filename", "")).name
        module_name = module_name_by_safe_filename.get(filename, filename)
        test_id: str = issue.get("test_id", "")
        is_halting = test_id in HALTING_BANDIT_CODES

        patterns.append(
            UnsafePattern(
                module_name=module_name,
                line_number=issue.get("line_number", 0),
                pattern_type=_bandit_issue_type(test_id, issue),
                bandit_code=test_id or None,
                is_halting=is_halting,
            )
        )
    return patterns


def _bandit_issue_type(test_id: str, issue: dict) -> str:
    """Map a bandit test_id to one of the canonical pattern_type values."""
    if test_id in HALTING_BANDIT_CODES:
        return "hardcoded_secret"
    test_name: str = issue.get("test_name", "")
    if "sql" in test_name.lower():
        return "fstring_sql"
    if "except" in test_name.lower():
        return "bare_except"
    return test_name or test_id or "unknown"


# ---------------------------------------------------------------------------
# AST-based checks
# ---------------------------------------------------------------------------

def _detect_bare_excepts(tree: ast.AST, module_name: str) -> list[UnsafePattern]:
    """Return UnsafePattern entries for bare except clauses."""
    patterns: list[UnsafePattern] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.type is None:
            patterns.append(
                UnsafePattern(
                    module_name=module_name,
                    line_number=node.lineno,
                    pattern_type="bare_except",
                    bandit_code=None,
                    is_halting=False,
                )
            )
    return patterns


def _detect_fstring_sql(source: str, module_name: str) -> list[UnsafePattern]:
    """Scan source text for f-string SQL patterns and .format() SQL patterns."""
    patterns: list[UnsafePattern] = []
    for i, line in enumerate(source.splitlines(), start=1):
        if _FSTRING_SQL_RE.search(line) or _FORMAT_SQL_RE.search(line):
            patterns.append(
                UnsafePattern(
                    module_name=module_name,
                    line_number=i,
                    pattern_type="fstring_sql",
                    bandit_code=None,
                    is_halting=False,
                )
            )
    return patterns


def _detect_missing_docstrings(tree: ast.AST, module_name: str) -> list[str]:
    """Return qualified function names that are missing docstrings."""
    missing: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = node.body
        has_docstring = (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        )
        if not has_docstring:
            missing.append(f"{module_name}.{node.name}")
    return missing


def _detect_missing_type_hints(tree: ast.AST, module_name: str) -> list[str]:
    """Return qualified function names with missing argument or return annotations."""
    missing: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        # Check return annotation
        has_return = node.returns is not None
        # Check that all args (excluding 'self' and 'cls') have annotations
        args_missing = any(
            arg.annotation is None
            for arg in node.args.args
            if arg.arg not in ("self", "cls")
        )
        if not has_return or args_missing:
            missing.append(f"{module_name}.{node.name}")
    return missing


def _detect_dead_code(tree: ast.AST, module_name: str) -> list[str]:
    """Return qualified names of functions defined but never called in this file.

    This is a file-scope analysis only: a function is considered dead if its
    name does not appear in any ast.Call node in the same file.
    """
    # Collect all defined function names
    defined: dict[str, int] = {}  # name → lineno
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defined[node.name] = node.lineno

    if not defined:
        return []

    # Collect all names that appear as calls
    called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            # Direct call: func_name(...)
            if isinstance(node.func, ast.Name):
                called.add(node.func.id)
            # Attribute call: obj.method(...) — track the method name
            elif isinstance(node.func, ast.Attribute):
                called.add(node.func.attr)

    dead = [
        f"{module_name}.{name}"
        for name in defined
        if name not in called
    ]
    return sorted(dead)


# ---------------------------------------------------------------------------
# Missing parameterization (unsafe SQL via missing_parameterization)
# ---------------------------------------------------------------------------

def _detect_missing_parameterization(source: str, module_name: str) -> list[UnsafePattern]:
    """Detect %-format or .format() used adjacent to SQL keywords."""
    patterns: list[UnsafePattern] = []
    for i, line in enumerate(source.splitlines(), start=1):
        if _FORMAT_SQL_RE.search(line):
            patterns.append(
                UnsafePattern(
                    module_name=module_name,
                    line_number=i,
                    pattern_type="missing_parameterization",
                    bandit_code=None,
                    is_halting=False,
                )
            )
    return patterns


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def run(git_raw: dict) -> CodeQuality:
    """Extract code quality signals from changed files.

    Args:
        git_raw: dict from GitFetcher.fetch()

    Returns:
        CodeQuality with complexity, unsafe patterns, coverage gaps, dead code.
    """
    python_files_changed: list[str] = git_raw.get("python_files_changed", [])
    diff_files: list[dict] = git_raw.get("diff_files", [])

    patch_by_filename: dict[str, str] = {
        f["filename"]: f.get("patch", "") for f in diff_files
    }

    # -----------------------------------------------------------------------
    # Reconstruct sources
    # -----------------------------------------------------------------------
    # module_name → (filepath, source, tree)
    parsed: list[tuple[str, str, ast.AST]] = []
    source_by_safe_name: dict[str, str] = {}   # safe_filename → source (for bandit)
    module_by_safe_name: dict[str, str] = {}   # safe_filename → module_name

    for filepath in python_files_changed:
        patch = patch_by_filename.get(filepath, "")
        if not patch:
            continue
        source = _extract_source_from_patch(patch)
        if not source.strip():
            continue
        try:
            tree = ast.parse(source, filename=filepath)
        except SyntaxError:
            log.debug("SyntaxError parsing %s; skipping", filepath)
            continue

        module_name = _path_to_module_name(filepath)
        parsed.append((module_name, source, tree))

        safe_name = filepath.replace("/", "__").replace("\\", "__")
        source_by_safe_name[safe_name] = source
        module_by_safe_name[safe_name] = module_name

    # -----------------------------------------------------------------------
    # Complexity (radon)
    # -----------------------------------------------------------------------
    complexity_scores: list[ComplexityEntry] = []
    for module_name, source, _ in parsed:
        complexity_scores.extend(_compute_complexity(source, module_name))

    # -----------------------------------------------------------------------
    # Security patterns (bandit + AST bare except + regex SQL)
    # -----------------------------------------------------------------------
    bandit_issues = _run_bandit(source_by_safe_name)
    bandit_patterns = _bandit_issues_to_patterns(bandit_issues, module_by_safe_name)

    ast_patterns: list[UnsafePattern] = []
    for module_name, source, tree in parsed:
        ast_patterns.extend(_detect_bare_excepts(tree, module_name))
        ast_patterns.extend(_detect_fstring_sql(source, module_name))

    unsafe_patterns = bandit_patterns + ast_patterns

    # Deduplicate by (module, line, pattern_type) — bandit and AST may overlap
    seen: set[tuple[str, int, str]] = set()
    deduped: list[UnsafePattern] = []
    for p in unsafe_patterns:
        key = (p.module_name, p.line_number, p.pattern_type)
        if key not in seen:
            seen.add(key)
            deduped.append(p)
    unsafe_patterns = deduped

    has_hardcoded_secret = any(p.is_halting for p in unsafe_patterns)

    # -----------------------------------------------------------------------
    # Missing docstrings + type hints
    # -----------------------------------------------------------------------
    missing_docstrings: list[str] = []
    missing_type_hints: list[str] = []
    for module_name, _, tree in parsed:
        missing_docstrings.extend(_detect_missing_docstrings(tree, module_name))
        missing_type_hints.extend(_detect_missing_type_hints(tree, module_name))

    # -----------------------------------------------------------------------
    # Dead code (file-scope)
    # -----------------------------------------------------------------------
    dead_code_paths: list[str] = []
    for module_name, _, tree in parsed:
        dead_code_paths.extend(_detect_dead_code(tree, module_name))

    # -----------------------------------------------------------------------
    # Coverage gaps — not computable without a .coverage file; return empty
    # -----------------------------------------------------------------------
    uncovered_paths: list[UncoveredPath] = []

    return CodeQuality(
        complexity_scores=complexity_scores,
        uncovered_paths=uncovered_paths,
        unsafe_patterns=unsafe_patterns,
        missing_docstrings=sorted(missing_docstrings),
        missing_type_hints=sorted(missing_type_hints),
        dead_code_paths=sorted(dead_code_paths),
        has_hardcoded_secret=has_hardcoded_secret,
    )
