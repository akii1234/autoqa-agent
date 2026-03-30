"""
agents/agent2/__init__.py
=========================
Agent 2 — Git Repo Intelligence

Orchestrates 4 sub-systems in parallel via asyncio.gather():
  ss1  →  DependencyGraph
  ss2  →  VulnerabilityReport   (depends on ss1 for transitive chain)
  ss3  →  CodeQuality
  ss4  →  ComponentSignal        (aggregates ss1 + ss2 + ss3)

INPUT:  raw dict from core/git_fetcher.py
OUTPUT: Agent2Output (core/contracts.py)

Note: ss2 (vulnerability) needs ss1's dep graph for transitive chain analysis.
      Run ss1 first, then ss2+ss3 in parallel, then ss4.
      Actual parallelism: asyncio.gather(ss2.run(), ss3.run())

Build order:
  Phase 1: ss1_dependency.py
  Phase 2: ss2_vulnerability.py + ss3_quality.py (parallel build)
  Phase 3: ss4_signal.py → this file
"""

import asyncio
import uuid
from datetime import datetime

from core.contracts import Agent2Output, HaltReason
from config.settings import CVSS_CRITICAL_THRESHOLD, HALTING_BANDIT_CODES

from agents.agent2.subsystems import ss1_dependency, ss2_vulnerability, ss3_quality, ss4_signal


async def run(git_raw: dict) -> Agent2Output:
    """
    Run all 4 sub-systems and merge into Agent2Output.

    Args:
        git_raw: dict returned by core.git_fetcher.GitFetcher.fetch()

    Returns:
        Agent2Output with halting_flags, warnings, and all sub-system outputs.
    """
    run_id = str(uuid.uuid4())[:8]
    t_start = datetime.utcnow()

    # Step 1: Dependency graph (needed by ss2 for transitive chain)
    dep_graph = await ss1_dependency.run(git_raw)

    # Step 2: Vulnerability + Quality in parallel (both independent of each other)
    vuln_report, code_quality = await asyncio.gather(
        ss2_vulnerability.run(git_raw, dep_graph),
        ss3_quality.run(git_raw),
    )

    # Step 3: Component signal aggregates all three
    component_signal = await ss4_signal.run(dep_graph, vuln_report, code_quality, git_raw)

    # Step 4: Compute halting flags
    halting_flags = _compute_halting_flags(dep_graph, vuln_report, code_quality)
    warnings      = _compute_warnings(dep_graph, vuln_report, code_quality)

    run_ms = int((datetime.utcnow() - t_start).total_seconds() * 1000)

    return Agent2Output(
        dependency_graph=dep_graph,
        vulnerability_report=vuln_report,
        code_quality=code_quality,
        component_signal=component_signal,
        meta={
            "files_changed":        git_raw.get("total_files_changed", 0),
            "lines_changed":        git_raw.get("total_lines_changed", 0),
            "python_files_changed": len(git_raw.get("python_files_changed", [])),
            "test_files_present":   len(git_raw.get("existing_test_files", [])) > 0,
            "run_ms":               run_ms,
        },
        agent2_score=component_signal.agent2_score,
        halting_flags=halting_flags,
        warnings=warnings,
        run_id=run_id,
    )


def _compute_halting_flags(dep_graph, vuln_report, code_quality) -> list[HaltReason]:
    flags = []
    if any(c.cvss_score >= CVSS_CRITICAL_THRESHOLD for c in vuln_report.critical):
        flags.append(HaltReason.CRITICAL_CVE)
    if code_quality.has_hardcoded_secret:
        flags.append(HaltReason.HARDCODED_SECRET)
    if dep_graph.circular_dep_in_prod_path:
        flags.append(HaltReason.CIRCULAR_DEP)
    if vuln_report.not_on_allowlist:
        cve_packages = {
            f.package.lower()
            for f in vuln_report.critical + vuln_report.high + vuln_report.medium
            if f.package
        }
        if any(pkg.lower() in cve_packages for pkg in vuln_report.not_on_allowlist):
            flags.append(HaltReason.PACKAGE_NOT_ALLOWED)
    return flags


def _compute_warnings(dep_graph, vuln_report, code_quality) -> list[str]:
    warnings = []
    if vuln_report.not_on_allowlist:
        warnings.append(f"New packages not on approved allowlist: {', '.join(vuln_report.not_on_allowlist)}")
    high_cc = [e for e in code_quality.complexity_scores if e.is_priority]
    if high_cc:
        warnings.append(f"{len(high_cc)} function(s) have cyclomatic complexity > 10")
    if code_quality.missing_docstrings:
        warnings.append(f"{len(code_quality.missing_docstrings)} changed function(s) missing docstrings")
    if vuln_report.high:
        warnings.append(f"{len(vuln_report.high)} high-severity CVE(s) found (not halting but review required)")
    return warnings
