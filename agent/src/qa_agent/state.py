"""LangGraph state and the records the agent produces.

State values are plain dicts/lists (model_dump) so the SQLite checkpointer can serialize them
without custom type allowlists.
"""

from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, Field

Priority = Literal["P1", "P2", "P3"]
Severity = Literal["blocker", "critical", "major", "minor", "trivial"]
CaseKind = Literal[
    "happy-path", "negative", "boundary", "permission", "state", "integration", "journey", "accessibility", "mobile"
]
# functional: business behaviour; accessibility: WCAG (axe or manual); compatibility: one browser
# or the mobile device only.
DefectCategory = Literal["functional", "accessibility", "compatibility"]
# Where the expected result comes from: a requirement (cite it), behaviour observed in the
# application without a requirement, or the agent's own inference. Only "requirement" is a
# real oracle; the others are listed for human review because a test may be confirming a bug.
Oracle = Literal["requirement", "observed", "inferred"]
Change = Literal["new", "changed", "unchanged", "removed"]
MaintenanceKind = Literal["ui_change", "regression", "requirement_change", "test_bug", "environment"]
CoverageOutcome = Literal["tested", "partial", "not_tested", "blocked"]
ScriptStatus = Literal["passing", "failing_defect", "blocked"]
# "unverified" is set by the pipeline when a verifier ends without a verdict; the tool rejects it.
VerdictStatus = Literal["confirmed", "not_reproducible", "works_as_designed", "unverified"]
FEATURE_ID = r"^[a-z0-9][a-z0-9-]{1,40}$"
REQUIREMENT_ID = r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,40}$"


class Note(BaseModel):
    phase: str
    title: str
    body: str


class Feature(BaseModel):
    id: str = Field(pattern=FEATURE_ID, description="kebab-case slug, e.g. cart, checkout, admin-orders")
    name: str
    area: str = ""
    description: str
    entry_url: str = ""
    roles: list[str] = Field(default_factory=list)
    business_rules: list[str] = Field(default_factory=list)
    risk: Literal["high", "medium", "low"] = "medium"
    requirement_refs: list[str] = Field(default_factory=list)
    kind: Literal["feature", "journey"] = "feature"
    spans: list[str] = Field(default_factory=list, description="journeys: the feature ids it crosses, in order")
    change: Change = Field("new", description="incremental runs: new / changed / removed since the baseline")


class Requirement(BaseModel):
    id: str = Field(
        pattern=REQUIREMENT_ID, description="the document's id (US-3) or acceptance criterion (US-3.2); R-<n> if none"
    )
    title: str
    text: str = Field(description="the testable statement, close to the document's wording")
    source: str = Field("", description="document path and section")


class RequirementExclusion(BaseModel):
    requirement_id: str
    reason: str


class Question(BaseModel):
    phase: str
    feature_id: str = ""
    requirement_id: str = ""
    question: str
    context: str = Field("", description="what you saw / what the documents say")
    assumption: str = Field(description="what the tests assume until someone answers")
    impact: str = Field("", description="what changes if the assumption is wrong")


class Answer(BaseModel):
    question: int = Field(description="1-based index into the run's questions (Q1 = the first)")
    answer: str
    by: str = "operator"


class Maintenance(BaseModel):
    phase: str
    file: str
    test: str = ""
    classification: MaintenanceKind
    summary: str
    defect_id: str = ""


class CaseRetirement(BaseModel):
    case_id: str
    reason: str


class Coverage(BaseModel):
    phase: str
    area: str
    outcome: CoverageOutcome
    details: str = ""


class TestData(BaseModel):
    __test__ = False  # not a pytest test class

    phase: str
    kind: str
    identifier: str
    note: str = ""


class ScopeDoc(BaseModel):
    objective: str
    in_scope: list[str]
    out_of_scope: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    entry_criteria: list[str] = Field(default_factory=list)
    exit_criteria: list[str] = Field(default_factory=list)
    environment: str = ""


class TestCase(BaseModel):
    __test__ = False  # not a pytest test class

    id: str
    feature_id: str
    title: str
    kind: CaseKind
    priority: Priority
    role: str = ""
    preconditions: list[str] = Field(default_factory=list)
    steps: list[str]
    expected: str
    requirement_refs: list[str] = Field(default_factory=list)
    oracle: Oracle = Field(description="requirement (cite requirement_refs), observed or inferred")
    oracle_note: str = Field("", description="for observed/inferred: why this expectation")
    rationale: str = ""
    automate: bool = True
    reviewed: bool = Field(False, description="set by the operator review, never by the agent")


class TestScript(BaseModel):
    __test__ = False  # not a pytest test class

    feature_id: str
    file: str
    case_ids: list[str]
    status: ScriptStatus
    notes: str = ""


class Defect(BaseModel):
    id: str
    phase: str
    feature_id: str
    case_id: str = ""
    title: str
    severity: Severity
    steps: list[str]
    expected: str
    actual: str
    requirement_refs: list[str] = Field(default_factory=list)
    oracle: Oracle = Field(description="requirement (cite requirement_refs), observed or inferred")
    category: DefectCategory = "functional"
    action_ids: list[str] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)
    test: str = ""


class Verdict(BaseModel):
    defect_id: str
    status: VerdictStatus
    summary: str
    severity: Severity
    reproduction: list[str] = Field(default_factory=list)
    action_ids: list[str] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)


class SessionLog(BaseModel):
    phase: str
    label: str
    turns: int = 0
    cost_usd: float = 0.0
    is_error: bool = False
    stop_reason: str | None = None
    result: str = ""


class RunState(TypedDict, total=False):
    run_id: str
    budget_usd: float
    baseline: dict
    notes: Annotated[list[dict], operator.add]
    requirements: Annotated[list[dict], operator.add]
    requirement_exclusions: Annotated[list[dict], operator.add]
    questions: Annotated[list[dict], operator.add]
    answers: Annotated[list[dict], operator.add]
    features: Annotated[list[dict], operator.add]
    coverage: Annotated[list[dict], operator.add]
    test_data: Annotated[list[dict], operator.add]
    scope_doc: dict
    test_cases: Annotated[list[dict], operator.add]
    retired_cases: Annotated[list[dict], operator.add]
    maintenance: Annotated[list[dict], operator.add]
    scripts: Annotated[list[dict], operator.add]
    defects: Annotated[list[dict], operator.add]
    verdicts: Annotated[list[dict], operator.add]
    sessions: Annotated[list[dict], operator.add]
    stability: dict
    lint: dict
    report_dir: str


class ExploreInput(TypedDict):
    feature: dict
    context: str
    lane: int


class AuthorInput(TypedDict):
    feature: dict
    cases: list[dict]
    context: str
    lane: int


class FixInput(TypedDict):
    feature: dict
    file: str
    findings: list[dict]
    cases: list[dict]
    lane: int


class MaintainInput(TypedDict):
    file: str
    feature: dict
    failures: list[dict]
    cases: list[dict]
    docs_diff: str
    context: str
    lane: int


class VerifyInput(TypedDict):
    defect: dict
    context: str
    lane: int
