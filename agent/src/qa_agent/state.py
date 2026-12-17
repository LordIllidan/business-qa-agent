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
CaseKind = Literal["happy-path", "negative", "boundary", "permission", "state", "integration"]
CoverageOutcome = Literal["tested", "partial", "not_tested", "blocked"]
ScriptStatus = Literal["passing", "failing_defect", "blocked"]
# "unverified" is set by the pipeline when a verifier ends without a verdict; the tool rejects it.
VerdictStatus = Literal["confirmed", "not_reproducible", "works_as_designed", "unverified"]
FEATURE_ID = r"^[a-z0-9][a-z0-9-]{1,40}$"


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
    rationale: str = ""
    automate: bool = True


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
    notes: Annotated[list[dict], operator.add]
    features: Annotated[list[dict], operator.add]
    coverage: Annotated[list[dict], operator.add]
    test_data: Annotated[list[dict], operator.add]
    scope_doc: dict
    test_cases: Annotated[list[dict], operator.add]
    scripts: Annotated[list[dict], operator.add]
    defects: Annotated[list[dict], operator.add]
    verdicts: Annotated[list[dict], operator.add]
    sessions: Annotated[list[dict], operator.add]
    stability: dict
    report_dir: str


class ExploreInput(TypedDict):
    feature: dict
    context: str


class AuthorInput(TypedDict):
    feature: dict
    cases: list[dict]
    context: str


class VerifyInput(TypedDict):
    defect: dict
    context: str
