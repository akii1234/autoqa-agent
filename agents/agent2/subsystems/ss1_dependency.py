"""
agents/agent2/subsystems/ss1_dependency.py
==========================================
Sub-system 1 — Dependency Graph Builder

Tools: ast (stdlib), networkx, sqlglot
Input: git_raw dict from GitFetcher
Output: DependencyGraph (core/contracts.py)

Algorithm:
1. For each changed .py file, extract '+' and context lines from patch → valid source
2. AST-parse each source for Import, ImportFrom, and string SQL literals
3. Resolve relative imports using file-path context
4. Build directed graph: A → B means "A imports B"
5. Find all simple cycles; flag circular_dep_in_prod_path if any cycle touches a non-test module
6. Blast radius per changed module = in-degree / max(total_nodes, 1) * 100
7. Parse SQL strings with sqlglot → extract table names
"""

from __future__ import annotations

import ast
import re
from typing import TYPE_CHECKING

import networkx as nx

try:
    import sqlglot
    import sqlglot.expressions as sqlglot_exp
    _SQLGLOT_AVAILABLE = True
except ImportError:
    _SQLGLOT_AVAILABLE = False

from core.contracts import (
    BlastRadiusEntry,
    DependencyEdge,
    DependencyGraph,
    ModuleRef,
)

# SQL keyword pattern — used to detect SQL strings worth sending to sqlglot
_SQL_KEYWORD_RE = re.compile(
    r"\b(SELECT|INSERT|UPDATE|DELETE|FROM|JOIN)\b", re.IGNORECASE
)


# ---------------------------------------------------------------------------
# Helpers — path / module name conversion
# ---------------------------------------------------------------------------

def _path_to_module_name(filepath: str) -> str:
    """Convert a file path to a dotted Python module name.

    Examples:
        "src/payments/processor.py"  → "src.payments.processor"
        "payments/__init__.py"       → "payments"
    """
    fp = filepath.replace("\\", "/")
    if fp.endswith("/__init__.py"):
        fp = fp[: -len("/__init__.py")]
    elif fp.endswith(".py"):
        fp = fp[:-3]
    return fp.replace("/", ".")


def _resolve_relative_import(filepath: str, module: str | None, level: int) -> str:
    """Resolve a relative import to an absolute dotted module name.

    Args:
        filepath: path of the file containing the import (e.g. "pkg/sub/mod.py")
        module:   the module string after 'from' (may be None for bare 'from . import x')
        level:    number of leading dots (1 = current package, 2 = parent, …)
    """
    parts = filepath.replace("\\", "/").split("/")
    # Drop the filename itself; what remains is the package path components.
    parts = parts[:-1]
    # Each extra level (beyond 1) goes up one package.
    for _ in range(level - 1):
        if parts:
            parts = parts[:-1]
    base = ".".join(parts) if parts else ""
    if module:
        return f"{base}.{module}" if base else module
    return base


def _is_test_module(module_name: str) -> bool:
    """Return True if the module is a test module (should not trigger prod-path flag)."""
    parts = module_name.split(".")
    return any(p.startswith("test_") or p.endswith("_test") for p in parts)


# ---------------------------------------------------------------------------
# Helpers — source extraction from git patch
# ---------------------------------------------------------------------------

def _extract_source_from_patch(patch: str) -> str:
    """Reconstruct the 'after' state of a file from a unified diff patch.

    Keeps lines that are additions ('+') or unchanged context (' ').
    Strips the leading diff character so the result can be passed to ast.parse().
    """
    lines: list[str] = []
    for line in patch.splitlines():
        if line.startswith("+++"):
            continue
        if line.startswith("+"):
            lines.append(line[1:])
        elif line.startswith(" "):
            lines.append(line[1:])
        # '-' (deleted) and '@@' hunk headers are discarded
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Helpers — SQL table extraction
# ---------------------------------------------------------------------------

def _extract_sql_tables(sql: str) -> list[str]:
    """Use sqlglot to parse a SQL string and return referenced table names."""
    if not _SQLGLOT_AVAILABLE:
        return []
    try:
        statements = sqlglot.parse(sql, error_level=sqlglot.ErrorLevel.IGNORE)
        tables: list[str] = []
        for stmt in statements:
            if stmt is None:
                continue
            for tbl in stmt.find_all(sqlglot_exp.Table):
                if tbl.name:
                    tables.append(tbl.name)
        return tables
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Helpers — AST walking
# ---------------------------------------------------------------------------

def _collect_imports(
    tree: ast.AST,
    source_module: str,
    filepath: str,
) -> list[DependencyEdge]:
    """Walk an AST and return import edges originating from source_module."""
    edges: list[DependencyEdge] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                edges.append(
                    DependencyEdge(
                        source=source_module,
                        target=alias.name,
                        edge_type="import",
                    )
                )

        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                if node.module:
                    # e.g. "from .helpers import fmt" → edge to <pkg>.helpers
                    target = _resolve_relative_import(filepath, node.module, node.level)
                    if target:
                        edges.append(
                            DependencyEdge(
                                source=source_module,
                                target=target,
                                edge_type="import",
                            )
                        )
                else:
                    # e.g. "from . import utils, other" → edge to <pkg>.utils, <pkg>.other
                    for alias in node.names:
                        target = _resolve_relative_import(filepath, alias.name, node.level)
                        if target:
                            edges.append(
                                DependencyEdge(
                                    source=source_module,
                                    target=target,
                                    edge_type="import",
                                )
                            )
            else:
                # Absolute import: "from payments.core import Processor"
                target = node.module or ""
                if target:
                    edges.append(
                        DependencyEdge(
                            source=source_module,
                            target=target,
                            edge_type="import",
                        )
                    )

    return edges


def _collect_sql_tables(tree: ast.AST) -> list[str]:
    """Walk an AST and extract table names from SQL string literals."""
    tables: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _SQL_KEYWORD_RE.search(node.value):
                tables.extend(_extract_sql_tables(node.value))
    return tables


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def run(git_raw: dict) -> DependencyGraph:
    """Build dependency graph from changed files in the PR.

    Args:
        git_raw: dict from GitFetcher.fetch()

    Returns:
        DependencyGraph with nodes, edges, blast_radius_scores, circular_deps.
    """
    python_files_changed: list[str] = git_raw.get("python_files_changed", [])
    diff_files: list[dict] = git_raw.get("diff_files", [])

    # Build a quick lookup: filename → patch text
    patch_by_filename: dict[str, str] = {
        f["filename"]: f.get("patch", "") for f in diff_files
    }

    # -----------------------------------------------------------------------
    # Step 1 — collect changed module names and their parsed sources
    # -----------------------------------------------------------------------
    changed_module_names: list[str] = []
    parsed_files: list[tuple[str, str, ast.AST]] = []  # (filepath, module_name, tree)

    for filepath in python_files_changed:
        module_name = _path_to_module_name(filepath)
        changed_module_names.append(module_name)

        patch = patch_by_filename.get(filepath, "")
        if not patch:
            continue

        source = _extract_source_from_patch(patch)
        if not source.strip():
            continue

        try:
            tree = ast.parse(source, filename=filepath)
        except SyntaxError:
            continue

        parsed_files.append((filepath, module_name, tree))

    # -----------------------------------------------------------------------
    # Step 2 — collect all edges and SQL tables
    # -----------------------------------------------------------------------
    all_edges: list[DependencyEdge] = []
    sql_tables: set[str] = set()

    for filepath, module_name, tree in parsed_files:
        all_edges.extend(_collect_imports(tree, module_name, filepath))
        sql_tables.update(_collect_sql_tables(tree))

    # -----------------------------------------------------------------------
    # Step 3 — build networkx directed graph
    # -----------------------------------------------------------------------
    G: nx.DiGraph = nx.DiGraph()

    # Seed with all changed modules (even those with no imports / syntax errors)
    for module_name in changed_module_names:
        G.add_node(module_name)

    # Add edges (and implicitly add target nodes)
    for edge in all_edges:
        G.add_edge(edge.source, edge.target)

    # -----------------------------------------------------------------------
    # Step 4 — build ModuleRef nodes map
    # -----------------------------------------------------------------------
    # Map filepath → module_name for changed files
    changed_path_map: dict[str, str] = {
        fp: _path_to_module_name(fp) for fp in python_files_changed
    }
    changed_module_set: set[str] = set(changed_module_names)

    nodes_map: dict[str, ModuleRef] = {}
    for module_name in G.nodes:
        # Find the file path if this module was in the diff
        path = ""
        for fp, mn in changed_path_map.items():
            if mn == module_name:
                path = fp
                break
        nodes_map[module_name] = ModuleRef(
            path=path,
            module_name=module_name,
            changed=module_name in changed_module_set,
        )

    # -----------------------------------------------------------------------
    # Step 5 — cycle detection
    # -----------------------------------------------------------------------
    circular_deps: list[list[str]] = []
    circular_dep_in_prod_path: bool = False

    for cycle in nx.simple_cycles(G):
        circular_deps.append(cycle)
        # Flag if at least one module in the cycle is NOT a test module
        if any(not _is_test_module(m) for m in cycle):
            circular_dep_in_prod_path = True

    # -----------------------------------------------------------------------
    # Step 6 — blast radius
    # -----------------------------------------------------------------------
    total_nodes = max(len(G.nodes), 1)
    blast_radius_scores: list[BlastRadiusEntry] = []

    for module_name in changed_module_names:
        if module_name in G:
            # in-degree = number of modules that directly import this module
            dependent_count = G.in_degree(module_name)
        else:
            dependent_count = 0
        score = (dependent_count / total_nodes) * 100.0
        blast_radius_scores.append(
            BlastRadiusEntry(
                module_name=module_name,
                dependent_count=dependent_count,
                blast_radius_score=score,
            )
        )

    # -----------------------------------------------------------------------
    # Step 7 — transitively affected modules
    # -----------------------------------------------------------------------
    # A module is transitively affected if it has a directed path to any
    # changed module (i.e., it imports a changed module, directly or transitively).
    transitively_affected: list[str] = []
    for node in G.nodes:
        if node in changed_module_set:
            continue
        for changed_mod in changed_module_set:
            if changed_mod in G and nx.has_path(G, node, changed_mod):
                transitively_affected.append(node)
                break

    # -----------------------------------------------------------------------
    # Assemble output
    # -----------------------------------------------------------------------
    return DependencyGraph(
        nodes=list(nodes_map.values()),
        edges=all_edges,
        circular_deps=circular_deps,
        circular_dep_in_prod_path=circular_dep_in_prod_path,
        blast_radius_scores=blast_radius_scores,
        sql_tables_touched=sorted(sql_tables),
        changed_modules=changed_module_names,
        transitively_affected=sorted(transitively_affected),
    )
