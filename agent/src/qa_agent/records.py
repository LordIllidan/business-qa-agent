"""In-process MCP tools the agent uses to record its work: requirements, app map (features and
journeys), notes, open questions, coverage ledger, test data registry, test scope, test cases,
test scripts, suite maintenance, defects and verdicts.

Each Claude session gets a fresh Collector and only the tools of its phase; the LangGraph node
turns the collected records into a state update. Validation lives here, so a weak record is
rejected with a reason the model can fix instead of polluting the report.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field
from typing import Any

from claude_agent_sdk import McpSdkServerConfig, SdkMcpTool, create_sdk_mcp_server, tool
from pydantic import BaseModel, ValidationError

from .state import (
    CaseRetirement,
    Coverage,
    Defect,
    Feature,
    Maintenance,
    Note,
    Question,
    Requirement,
    RequirementExclusion,
    ScopeDoc,
    TestCase,
    TestData,
    TestScript,
    Verdict,
)

_EXPLORING = ["add_note", "record_coverage", "register_test_data", "report_defect", "ask_question"]
PHASE_TOOLS = {
    "discover": [*_EXPLORING, "record_requirement", "record_feature"],
    "explore": [*_EXPLORING, "record_feature"],
    "journeys": [*_EXPLORING, "record_journey"],
    "plan": ["add_note", "set_scope", "add_test_case", "exclude_requirement", "retire_test_case", "ask_question"],
    "author": ["add_note", "submit_test", "report_defect", "record_coverage", "register_test_data"],
    "fix": ["add_note", "submit_test", "report_defect"],
    "maintain": ["add_note", "submit_test", "report_defect", "record_maintenance", "register_test_data"],
    "verify": ["add_note", "submit_verdict"],
}
RECORD_LISTS = (
    "notes",
    "requirements",
    "requirement_exclusions",
    "questions",
    "features",
    "coverage",
    "test_data",
    "test_cases",
    "retired_cases",
    "maintenance",
    "scripts",
    "defects",
    "verdicts",
)


def _ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _err(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "is_error": True}


@dataclass
class Collector:
    phase: str
    known_features: set[str] = field(default_factory=set)
    known_requirements: set[str] = field(default_factory=set)
    existing_cases: set[str] = field(default_factory=set)
    allowed_cases: set[str] = field(default_factory=set)
    defect_under_test: str | None = None
    notes: list[Note] = field(default_factory=list)
    requirements: list[Requirement] = field(default_factory=list)
    requirement_exclusions: list[RequirementExclusion] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)
    retired_cases: list[CaseRetirement] = field(default_factory=list)
    maintenance: list[Maintenance] = field(default_factory=list)
    features: list[Feature] = field(default_factory=list)
    coverage: list[Coverage] = field(default_factory=list)
    test_data: list[TestData] = field(default_factory=list)
    scope_doc: ScopeDoc | None = None
    test_cases: list[TestCase] = field(default_factory=list)
    scripts: list[TestScript] = field(default_factory=list)
    defects: list[Defect] = field(default_factory=list)
    verdicts: list[Verdict] = field(default_factory=list)

    def as_update(self) -> dict[str, Any]:
        update: dict[str, Any] = {name: [r.model_dump() for r in getattr(self, name)] for name in RECORD_LISTS}
        if self.scope_doc is not None:
            update["scope_doc"] = self.scope_doc.model_dump()
        return update

    def next_case_id(self, feature_id: str) -> str:
        """TC-<feature>-NN, continuing after the cases of earlier sessions (and the baseline)."""
        used = self.existing_cases | {c.id for c in self.test_cases}
        n = 1
        while f"TC-{feature_id}-{n:02d}" in used:
            n += 1
        return f"TC-{feature_id}-{n:02d}"

    def unknown_requirements(self, refs: list[str]) -> list[str]:
        known = self.known_requirements | {r.id for r in self.requirements}
        return [r for r in refs if known and r not in known]


def _schema(model: type[BaseModel], exclude: set[str]) -> dict[str, Any]:
    schema = model.model_json_schema()
    schema["properties"] = {k: v for k, v in schema["properties"].items() if k not in exclude}
    schema["required"] = [k for k in schema.get("required", []) if k not in exclude]
    schema.pop("title", None)
    return schema


def build_tools(collector: Collector) -> list[SdkMcpTool[Any]]:
    c = collector

    @tool("add_note", "Save a fact later phases need (navigation, flows, API calls, quirks).", _schema(Note, {"phase"}))
    async def add_note(args: dict[str, Any]) -> dict[str, Any]:
        c.notes.append(Note(phase=c.phase, title=args["title"], body=args["body"]))
        return _ok("note saved")

    @tool(
        "record_feature",
        "Add a business feature to the application map (or refine one: same id replaces it). One feature = "
        "one capability a user recognises (e.g. 'cart', 'checkout'), not one page.",
        _schema(Feature, set()),
    )
    async def record_feature(args: dict[str, Any]) -> dict[str, Any]:
        try:
            feature = Feature(**args)
        except ValidationError as exc:
            return _err(str(exc))
        if feature.kind != "feature":
            return _err("journeys are recorded in the journeys phase; use kind=feature here")
        c.features = [f for f in c.features if f.id != feature.id] + [feature]
        return _ok(f"feature {feature.id} recorded")

    @tool(
        "record_requirement",
        "Record one testable requirement from the documents (same id replaces it). Use the document's id; "
        "for a story with several acceptance criteria record each criterion as <story>.<n> (US-3.2).",
        _schema(Requirement, set()),
    )
    async def record_requirement(args: dict[str, Any]) -> dict[str, Any]:
        try:
            requirement = Requirement(**args)
        except ValidationError as exc:
            return _err(str(exc))
        c.requirements = [r for r in c.requirements if r.id != requirement.id] + [requirement]
        return _ok(f"requirement {requirement.id} recorded")

    @tool(
        "record_journey",
        "Record an end-to-end user journey that crosses features (e.g. log in -> buy -> see the order -> "
        "admin cancels it). spans = the known feature ids it crosses, in order (at least two).",
        _schema(Feature, {"kind", "change"}),
    )
    async def record_journey(args: dict[str, Any]) -> dict[str, Any]:
        try:
            journey = Feature(**{k: v for k, v in args.items() if k not in ("kind", "change")}, kind="journey")
        except ValidationError as exc:
            return _err(str(exc))
        if len(set(journey.spans)) < 2:
            return _err("a journey spans at least two different features")
        unknown = [f for f in journey.spans if c.known_features and f not in c.known_features]
        if unknown:
            return _err(f"unknown feature ids in spans: {unknown}; known: {sorted(c.known_features)}")
        if journey.id in c.known_features:
            return _err(f"{journey.id!r} is a feature id; give the journey its own id (e.g. journey-purchase)")
        c.features = [f for f in c.features if f.id != journey.id] + [journey]
        return _ok(f"journey {journey.id} recorded")

    @tool(
        "ask_question",
        "Record an open question for the analyst / product owner when the documents are silent, ambiguous or "
        "contradict the application. State the assumption the tests use until someone answers.",
        _schema(Question, {"phase"}),
    )
    async def ask_question(args: dict[str, Any]) -> dict[str, Any]:
        try:
            question = Question(phase=c.phase, **args)
        except ValidationError as exc:
            return _err(str(exc))
        if not question.assumption.strip():
            return _err("state the assumption the tests use until the question is answered")
        c.questions.append(question)
        return _ok("question recorded")

    @tool(
        "record_coverage",
        "Record what was (or was not) exercised and how it ended, so gaps are visible in the report. "
        "not_tested/blocked need details (why).",
        _schema(Coverage, {"phase"}),
    )
    async def record_coverage(args: dict[str, Any]) -> dict[str, Any]:
        try:
            entry = Coverage(phase=c.phase, **args)
        except ValidationError as exc:
            return _err(str(exc))
        if entry.outcome in ("not_tested", "blocked") and not entry.details.strip():
            return _err("explain in details why it was not tested / blocked")
        c.coverage.append(entry)
        return _ok("coverage recorded")

    @tool(
        "register_test_data",
        "Register an object you created in the application (account, order, record) by its identifier, "
        "never a secret. Only objects registered here may be modified or deleted later.",
        _schema(TestData, {"phase"}),
    )
    async def register_test_data(args: dict[str, Any]) -> dict[str, Any]:
        try:
            c.test_data.append(TestData(phase=c.phase, **args))
        except ValidationError as exc:
            return _err(str(exc))
        return _ok("test data registered")

    @tool(
        "report_defect",
        "Report behaviour that contradicts a requirement, a documented rule or an obvious expectation. "
        "An independent verifier will reproduce it, so give exact steps and evidence (action_ids from "
        "browser tools, screenshots, or the failing test).",
        _schema(Defect, {"id", "phase"}),
    )
    async def report_defect(args: dict[str, Any]) -> dict[str, Any]:
        defect_id = f"D-{secrets.token_hex(3)}"
        try:
            defect = Defect(id=defect_id, phase=c.phase, **args)
        except ValidationError as exc:
            return _err(str(exc))
        if not (defect.action_ids or defect.screenshots or defect.test):
            return _err("add evidence: action_ids, screenshots or the failing test (file::name)")
        if not defect.steps:
            return _err("add reproduction steps")
        if defect.oracle == "requirement" and not defect.requirement_refs:
            return _err("oracle=requirement needs requirement_refs; otherwise use observed or inferred")
        c.defects.append(defect)
        return _ok(json.dumps({"defect_id": defect_id, "status": "queued for verification"}))

    @tool(
        "set_scope",
        "Set the test scope document: objective, in/out of scope, risks, assumptions, entry/exit criteria.",
        _schema(ScopeDoc, set()),
    )
    async def set_scope(args: dict[str, Any]) -> dict[str, Any]:
        try:
            c.scope_doc = ScopeDoc(**args)
        except ValidationError as exc:
            return _err(str(exc))
        return _ok("scope saved")

    @tool(
        "add_test_case",
        "Add one test case to the scope. The id is assigned (TC-<feature>-NN). Steps and expected result "
        "are written for a business reader; automate=false for cases that need a human (e.g. e-mails, print).",
        _schema(TestCase, {"id", "reviewed"}),
    )
    async def add_test_case(args: dict[str, Any]) -> dict[str, Any]:
        args = {k: v for k, v in args.items() if k != "reviewed"}
        feature_id = str(args.get("feature_id", ""))
        if c.known_features and feature_id not in c.known_features:
            return _err(f"unknown feature_id {feature_id!r}; known: {sorted(c.known_features)}")
        try:
            case = TestCase(id=c.next_case_id(feature_id), **args)
        except ValidationError as exc:
            return _err(str(exc))
        unknown = c.unknown_requirements(case.requirement_refs)
        if unknown:
            known = sorted(c.known_requirements | {r.id for r in c.requirements})
            return _err(f"unknown requirement ids {unknown}; use the exact recorded ids: {known}")
        if case.oracle == "requirement" and not case.requirement_refs:
            return _err("oracle=requirement needs requirement_refs; otherwise use observed or inferred + oracle_note")
        if case.oracle != "requirement" and not case.oracle_note.strip():
            return _err("explain in oracle_note where the expected result comes from")
        c.test_cases.append(case)
        return _ok(json.dumps({"case_id": case.id}))

    @tool(
        "exclude_requirement",
        "Leave a requirement out of the test scope on purpose, with the reason (e.g. needs a payment provider).",
        _schema(RequirementExclusion, set()),
    )
    async def exclude_requirement(args: dict[str, Any]) -> dict[str, Any]:
        try:
            exclusion = RequirementExclusion(**args)
        except ValidationError as exc:
            return _err(str(exc))
        if c.unknown_requirements([exclusion.requirement_id]):
            return _err(f"unknown requirement id {exclusion.requirement_id!r}")
        if not exclusion.reason.strip():
            return _err("give the reason")
        c.requirement_exclusions.append(exclusion)
        return _ok("requirement excluded")

    @tool(
        "retire_test_case",
        "Retire an existing test case (from the baseline) that no longer applies, with the reason.",
        _schema(CaseRetirement, set()),
    )
    async def retire_test_case(args: dict[str, Any]) -> dict[str, Any]:
        try:
            retirement = CaseRetirement(**args)
        except ValidationError as exc:
            return _err(str(exc))
        if retirement.case_id not in c.existing_cases:
            return _err(f"unknown existing case {retirement.case_id!r}")
        c.retired_cases.append(retirement)
        return _ok("case retired")

    @tool(
        "record_maintenance",
        "Classify one failing baseline test: ui_change (locators/flow changed, test fixed, behaviour the same), "
        "regression (application now wrong: report_defect first and cite defect_id), requirement_change "
        "(documents changed, assertion updated), test_bug (test was wrong), environment (data/infra).",
        _schema(Maintenance, {"phase"}),
    )
    async def record_maintenance(args: dict[str, Any]) -> dict[str, Any]:
        try:
            entry = Maintenance(phase=c.phase, **args)
        except ValidationError as exc:
            return _err(str(exc))
        if entry.classification == "regression" and entry.defect_id not in {d.id for d in c.defects}:
            return _err("report the regression with report_defect first and pass its defect_id")
        c.maintenance.append(entry)
        return _ok("maintenance recorded")

    @tool(
        "submit_test",
        "Register a test file of the regression suite and the test cases it automates. status: passing "
        "(green against the app), failing_defect (red because of a defect you reported first), blocked.",
        _schema(TestScript, set()),
    )
    async def submit_test(args: dict[str, Any]) -> dict[str, Any]:
        try:
            script = TestScript(**args)
        except ValidationError as exc:
            return _err(str(exc))
        unknown = [cid for cid in script.case_ids if c.allowed_cases and cid not in c.allowed_cases]
        if unknown:
            return _err(f"case ids not assigned to this session: {unknown}")
        name = script.file.removeprefix("tests/")
        if not (name.startswith("test_") and name.endswith(".py")):
            return _err("file must be a test module under tests/, e.g. test_cart.py")
        # A fix session re-submits a test that an earlier session already tied to a reported defect.
        if script.status == "failing_defect" and not c.defects and c.phase != "fix":
            return _err("report the defect with report_defect before submitting a failing test")
        c.scripts.append(script.model_copy(update={"file": name}))
        return _ok("test registered")

    @tool(
        "submit_verdict",
        "Submit the verification verdict for the defect under test, exactly once.",
        _schema(Verdict, {"defect_id"}),
    )
    async def submit_verdict(args: dict[str, Any]) -> dict[str, Any]:
        if c.verdicts:
            return _err("verdict already submitted; finish the session")
        try:
            verdict = Verdict(defect_id=c.defect_under_test or "", **args)
        except ValidationError as exc:
            return _err(str(exc))
        if verdict.status == "unverified":
            return _err("choose confirmed, not_reproducible or works_as_designed")
        if verdict.status == "confirmed" and not (verdict.reproduction and (verdict.action_ids or verdict.screenshots)):
            return _err("a confirmed verdict needs reproduction steps and action_ids or screenshots")
        c.verdicts.append(verdict)
        return _ok("verdict recorded")

    available = {t.name: t for t in (
        add_note, record_feature, record_requirement, record_journey, ask_question, record_coverage,
        register_test_data, report_defect, set_scope, add_test_case, exclude_requirement, retire_test_case,
        record_maintenance, submit_test, submit_verdict,
    )}  # fmt: skip
    return [available[name] for name in PHASE_TOOLS[c.phase]]


def build_records_server(collector: Collector) -> McpSdkServerConfig:
    return create_sdk_mcp_server(name="qa", version="0.1.0", tools=build_tools(collector))
