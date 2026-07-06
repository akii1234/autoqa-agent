"""
core/contracts.py
=================
Single source of truth for ALL pydantic output models.
Every agent consumes and produces models from this file.
Never pass raw dicts between agents.

Build order: this file is always built FIRST (Phase 0).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class Severity(str, Enum):
    CRITICAL = "critical"   # CVSS >= 9.0 → halting flag
    HIGH     = "high"       # CVSS 7.0–8.9
    MEDIUM   = "medium"     # CVSS 4.0–6.9
    LOW      = "low"        # CVSS < 4.0
    NONE     = "none"


class TestCaseType(str, Enum):
    HAPPY_PATH   = "happy_path"
    BOUNDARY     = "boundary"
    NEGATIVE     = "negative"
    REGULATORY   = "regulatory"
    ASYNC_EDGE   = "async_edge"


class HaltReason(str, Enum):
    CRITICAL_CVE         = "critical_cve"
    HARDCODED_SECRET     = "hardcoded_secret"
    CIRCULAR_DEP         = "circular_dep_in_prod_path"
    PACKAGE_NOT_ALLOWED  = "package_not_on_approved_allowlist_with_cve"
    LOW_CONFIDENCE       = "confidence_score_below_threshold"


# ---------------------------------------------------------------------------
# Shared primitives
# ---------------------------------------------------------------------------

class ModuleRef(BaseModel):
    """Reference to a Python module within the repo."""
    path: str                   # relative path e.g. "src/payments/processor.py"
    module_name: str            # dotted name e.g. "payments.processor"
    changed: bool = False       # True if this module is in the PR diff


class RegulatoryTag(str, Enum):
    CTR                  = "CTR"
    AML                  = "AML"
    SOX                  = "SOX"
    STR                  = "STR"
    REGULATORY_REPORTING = "regulatory_reporting"
    ACCESS_CONTROL       = "access_control"
    EVENT_STREAMING      = "event_streaming"
    IDEMPOTENCY          = "idempotency"


# ---------------------------------------------------------------------------
# Agent 1 output — Jira Quality
# ---------------------------------------------------------------------------

class AcceptanceCriterion(BaseModel):
    text: str
    is_testable: bool           # does it have a clear pass/fail condition?
    ambiguity_score: float      # 0.0 (clear) to 1.0 (very ambiguous)


class TicketQualityOutput(BaseModel):
    """Output contract for Agent 1 — Jira Quality Checker."""
    ticket_id: str
    summary: str
    description: str
    acceptance_criteria: list[AcceptanceCriterion] = Field(default_factory=list)
    linked_issues: list[str]    = Field(default_factory=list)
    labels: list[str]           = Field(default_factory=list)

    # Scores
    ac_completeness_score: float    # 0–100: do ACs cover happy + edge paths?
    ambiguity_score: float          # 0–100: lower = clearer ticket
    linked_coverage_score: float    # 0–100: are deps/blockers referenced?
    context_sufficiency_score: float # 0–100: enough to infer edge case behaviour?
    ticket_quality_score: float     # 0–100: composite, fed into confidence gate

    # Gaps surfaced for Agent 3 reconciliation
    gaps: list[str] = Field(default_factory=list)

    # Jira Agent enhancements (optional — None when running legacy path)
    structured_requirements: StructuredRequirements | None = None
    traceability_matrix: TraceabilityMatrix | None = None
    linked_issue_context: list[LinkedIssueContext] | None = None


# ---------------------------------------------------------------------------
# Jira Agent models — Requirement extraction & traceability
# ---------------------------------------------------------------------------

class Requirement(BaseModel):
    """A structured requirement extracted from a Jira ticket."""
    id: str                                # e.g. "REQ-001"
    text: str                              # normalized requirement statement
    source_field: str                      # "description" | "acceptance_criteria" | "linked:{ticket_id}"
    source_ticket: str                     # ticket ID it originated from
    category: str                          # "functional" | "non_functional" | "constraint" | "dependency"
    linked_acs: list[str] = Field(default_factory=list)


class StructuredRequirements(BaseModel):
    """Output of requirement extraction — structured view of a Jira ticket."""
    ticket_id: str
    requirements: list[Requirement]
    epic_context: str | None = None
    dependency_requirements: list[Requirement] = Field(default_factory=list)
    total_requirements: int


class LinkedIssueContext(BaseModel):
    """Context from a linked Jira issue."""
    ticket_id: str
    summary: str
    relationship: str                      # "blocks" | "blocked_by" | "subtask_of" | "epic_child" | "related"
    description: str


class TraceabilityEntry(BaseModel):
    """One row in the traceability matrix."""
    requirement_id: str
    source_ticket: str
    source_field: str
    source_text: str
    ac_text: str | None = None
    ac_testable: bool = False
    coverage_status: str                   # "covered" | "partial" | "uncovered"


class CoverageSummary(BaseModel):
    """Aggregate coverage stats for the traceability matrix."""
    total_requirements: int
    covered: int
    partial: int
    uncovered: int
    coverage_percent: float


class TraceabilityMatrix(BaseModel):
    """Full traceability matrix mapping requirements to ACs."""
    ticket_id: str
    entries: list[TraceabilityEntry]
    coverage_summary: CoverageSummary


# ---------------------------------------------------------------------------
# Agent 2 Sub-system 1 — Dependency Graph
# ---------------------------------------------------------------------------

class DependencyEdge(BaseModel):
    source: str     # module_name
    target: str     # module_name
    edge_type: str  # "import" | "call" | "sql_lineage"


class BlastRadiusEntry(BaseModel):
    module_name: str
    dependent_count: int        # how many modules depend on this
    blast_radius_score: float   # 0–100


class DependencyGraph(BaseModel):
    """Sub-system 1 output."""
    nodes: list[ModuleRef]
    edges: list[DependencyEdge]
    circular_deps: list[list[str]]          # each inner list = one cycle
    circular_dep_in_prod_path: bool         # halting flag trigger
    blast_radius_scores: list[BlastRadiusEntry]
    sql_tables_touched: list[str]           # table names from SQL lineage
    changed_modules: list[str]              # module_names in the diff
    transitively_affected: list[str]        # not changed but depend on changed


# ---------------------------------------------------------------------------
# Agent 2 Sub-system 2 — Vulnerability Report
# ---------------------------------------------------------------------------

class CVEFinding(BaseModel):
    package: str
    installed_version: str
    cve_id: str
    cvss_score: float
    severity: Severity
    fix_version: str | None
    has_known_exploit: bool = False
    transitive: bool = False    # True = not a direct dep, found in chain


class LicenceFlag(BaseModel):
    package: str
    licence: str                # e.g. "GPL-3.0"
    risk: str                   # "high" | "medium" | "review"


class SBOMDelta(BaseModel):
    added: list[str]
    removed: list[str]
    version_bumped: list[str]


class VulnerabilityReport(BaseModel):
    """Sub-system 2 output."""
    critical: list[CVEFinding]
    high: list[CVEFinding]
    medium: list[CVEFinding]
    low: list[CVEFinding]
    not_on_allowlist: list[str]     # package names new to the PR, not on the approved allowlist
    licence_flags: list[LicenceFlag]
    sbom_delta: SBOMDelta
    transitive_chain_checked: bool  # did we walk the full transitive tree?


# ---------------------------------------------------------------------------
# Agent 2 Sub-system 3 — Code Quality
# ---------------------------------------------------------------------------

class ComplexityEntry(BaseModel):
    module_name: str
    function_name: str
    cyclomatic_complexity: int
    is_priority: bool           # True if CC > 10


class UncoveredPath(BaseModel):
    module_name: str
    function_name: str
    line_range: tuple[int, int]
    coverage_before: float      # % before this PR
    coverage_after: float       # % after this PR


class UnsafePattern(BaseModel):
    module_name: str
    line_number: int
    pattern_type: str           # "bare_except" | "fstring_sql" | "hardcoded_secret" | "missing_parameterization"
    bandit_code: str | None     # e.g. "B106"
    is_halting: bool            # True only for hardcoded secrets


class CodeQuality(BaseModel):
    """Sub-system 3 output."""
    complexity_scores: list[ComplexityEntry]
    uncovered_paths: list[UncoveredPath]
    unsafe_patterns: list[UnsafePattern]
    missing_docstrings: list[str]       # function qualified names
    missing_type_hints: list[str]       # function qualified names
    dead_code_paths: list[str]          # do NOT generate tests for these
    has_hardcoded_secret: bool          # halting flag trigger


# ---------------------------------------------------------------------------
# Agent 2 Sub-system 4 — Component Signal
# ---------------------------------------------------------------------------

class ComponentRiskEntry(BaseModel):
    module_name: str
    risk_score: float               # 0–100, composite
    blast_radius_rank: float
    vuln_severity_score: float
    complexity_score: float
    change_frequency: float         # from run history; 0.5 default on first run
    regulatory_tags: list[RegulatoryTag] = Field(default_factory=list)
    test_priority: int              # 1 = test first


class ComponentSignal(BaseModel):
    """Sub-system 4 output."""
    priority_queue: list[ComponentRiskEntry]    # sorted by test_priority asc
    regulatory_tagged_modules: list[str]        # module_names with any regulatory tag
    agent2_score: float                         # 0–100, rolled-up for confidence gate


# ---------------------------------------------------------------------------
# Agent 2 combined output
# ---------------------------------------------------------------------------

class Agent2Output(BaseModel):
    """Full Agent 2 output contract passed to Agent 3 and the confidence gate."""
    dependency_graph: DependencyGraph
    vulnerability_report: VulnerabilityReport
    code_quality: CodeQuality
    component_signal: ComponentSignal
    meta: dict[str, Any]            # files_changed, lines_changed, run_ms, etc.
    agent2_score: float             # mirrors component_signal.agent2_score
    halting_flags: list[HaltReason]
    warnings: list[str]
    run_id: str
    timestamp: datetime = Field(default_factory=datetime.utcnow)


# ---------------------------------------------------------------------------
# Agent 3 output — Reconciler
# ---------------------------------------------------------------------------

class ReconciliationGap(BaseModel):
    gap_type: str       # "ac_no_code_path" | "code_path_no_ac" | "assumption_gap" | "regulatory_gap"
    description: str
    module_name: str | None
    ac_text: str | None
    severity: str       # "high" | "medium" | "low"
    edge_case_seed: str # becomes a test case candidate in Agent 4


class Agent3Output(BaseModel):
    """Reconciler output — fed directly into confidence gate and Agent 4."""
    ac_to_code_coverage: dict[str, str | None]  # AC text → matched module or None
    code_to_ac_coverage: dict[str, str | None]  # module → matched AC or None
    gaps: list[ReconciliationGap]
    reconciliation_score: float     # 0–100, fed into confidence gate
    edge_case_seeds: list[str]      # pre-digested gap descriptions for Agent 4


# ---------------------------------------------------------------------------
# Confidence Gate
# ---------------------------------------------------------------------------

class ConfidenceScoreBreakdown(BaseModel):
    ticket_quality_score: float
    agent2_score: float
    reconciliation_score: float
    composite_score: float
    threshold: float = 60.0
    passed: bool


class HaltReport(BaseModel):
    """Produced when confidence gate fails. Sent back to developer."""
    run_id: str
    confidence_breakdown: ConfidenceScoreBreakdown
    halt_reasons: list[HaltReason]
    ticket_gaps: list[str]
    code_issues: list[str]
    reconciliation_gaps: list[str]
    recommended_actions: list[str]
    timestamp: datetime = Field(default_factory=datetime.utcnow)


# ---------------------------------------------------------------------------
# Agent 4 output — Test Cases
# ---------------------------------------------------------------------------

class TestCase(BaseModel):
    test_id: str
    module_name: str
    function_name: str
    test_type: TestCaseType
    description: str                # plain English: what this test verifies
    preconditions: list[str]
    inputs: dict[str, Any]
    expected_outcome: str
    source_ac: str | None           # which AC this covers, if any
    source_gap: str | None          # which reconciliation gap this covers
    risk_score: float               # inherited from ComponentSignal
    regulatory_tags: list[RegulatoryTag] = Field(default_factory=list)
    requires_mock: list[str]        # e.g. ["kinesis", "rds", "lambda"]
    pattern_id: str | None = None   # set when a skill pattern was matched


class Agent4Output(BaseModel):
    test_cases: list[TestCase]
    total_generated: int
    modules_covered: list[str]
    modules_skipped: list[str]      # dead code or out of confidence budget


# ---------------------------------------------------------------------------
# Agent 5 output — Domain Edge Cases
# ---------------------------------------------------------------------------

class DomainEdgeCase(BaseModel):
    triggered_by_tag: RegulatoryTag
    module_name: str
    edge_case_description: str
    test_inputs: dict[str, Any]
    expected_behaviour: str
    rule_reference: str             # e.g. "CTR_threshold_10L"


class Agent5Output(BaseModel):
    edge_cases: list[DomainEdgeCase]
    tags_triggered: list[RegulatoryTag]
    merged_test_cases: list[TestCase]   # Agent4 cases + domain cases combined


# ---------------------------------------------------------------------------
# Agent 6 output — Test Writer
# ---------------------------------------------------------------------------

class GeneratedTestFile(BaseModel):
    file_path: str          # e.g. "tests/autoqa/test_payment_processor.py"
    module_under_test: str
    test_count: int
    content: str            # actual pytest file content
    conftest_updated: bool


class Agent6Output(BaseModel):
    generated_files: list[GeneratedTestFile]
    conftest_path: str
    total_tests_written: int


# ---------------------------------------------------------------------------
# Agent 7 output — Dispatch
# ---------------------------------------------------------------------------

class DispatchResult(BaseModel):
    github_comment_url: str | None
    jira_comment_id: str | None
    jira_subtasks_created: list[str]
    report_path: str | None         # local path to HTML/PDF SOX report
    pytest_files_path: str          # directory where pytest files were written
    dispatch_errors: list[str]      # non-fatal errors during dispatch


# ---------------------------------------------------------------------------
# Top-level run result
# ---------------------------------------------------------------------------

class AutoQARunResult(BaseModel):
    """Complete result of one AutoQA run."""
    run_id: str
    phase1_passed: bool
    confidence_breakdown: ConfidenceScoreBreakdown | None
    halt_report: HaltReport | None
    agent6_output: Agent6Output | None
    dispatch_result: DispatchResult | None
    timestamp: datetime = Field(default_factory=datetime.utcnow)
