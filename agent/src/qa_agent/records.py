"""In-process MCP tools the agent uses to record its work: app map (features), notes, coverage
ledger, test data registry, test scope, test cases, test scripts, defects and verdicts.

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

from .state import Coverage, Defect, Feature, Note, ScopeDoc, TestCase, TestData, TestScript, Verdict

PHASE_TOOLS = {
    "discover": ["add_note", "record_feature", "record_coverage", "register_test_data", "report_defect"],
    "explore": ["add_note", "record_feature", "record_coverage", "register_test_data", "report_defect"],
    "plan": ["add_note", "set_scope", "add_test_case"],
    "author": ["add_note", "submit_test", "report_defect", "record_coverage", "register_test_data"],
    "verify": ["add_note", "submit_verdict"],
}


def _ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _err(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "is_error": True}


@dataclass
class Collector:
    phase: str
    known_features: set[str] = field(default_factory=set)
    allowed_cases: set[str] = field(default_factory=set)
    defect_under_test: str | None = None
    notes: list[Note] = field(default_factory=list)
    features: list[Feature] = field(default_factory=list)
    coverage: list[Coverage] = field(default_factory=list)
    test_data: list[TestData] = field(default_factory=list)
    scope_doc: ScopeDoc | None = None
    test_cases: list[TestCase] = field(default_factory=list)
    scripts: list[TestScript] = field(default_factory=list)
    defects: list[Defect] = field(default_factory=list)
    verdicts: list[Verdict] = field(default_factory=list)

    def as_update(self) -> dict[str, Any]:
        update: dict[str, Any] = {
            name: [r.model_dump() for r in getattr(self, name)]
            for name in ("notes", "features", "coverage", "test_data", "test_cases", "scripts", "defects", "verdicts")
        }
        if self.scope_doc is not None:
            update["scope_doc"] = self.scope_doc.model_dump()
        return update

    def next_case_id(self, feature_id: str) -> str:
        count = sum(1 for c in self.test_cases if c.feature_id == feature_id)
        return f"TC-{feature_id}-{count + 1:02d}"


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
        c.features = [f for f in c.features if f.id != feature.id] + [feature]
        return _ok(f"feature {feature.id} recorded")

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
        _schema(TestCase, {"id"}),
    )
    async def add_test_case(args: dict[str, Any]) -> dict[str, Any]:
        feature_id = str(args.get("feature_id", ""))
        if c.known_features and feature_id not in c.known_features:
            return _err(f"unknown feature_id {feature_id!r}; known: {sorted(c.known_features)}")
        try:
            case = TestCase(id=c.next_case_id(feature_id), **args)
        except ValidationError as exc:
            return _err(str(exc))
        c.test_cases.append(case)
        return _ok(json.dumps({"case_id": case.id}))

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
        if script.status == "failing_defect" and not c.defects:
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
        add_note, record_feature, record_coverage, register_test_data, report_defect,
        set_scope, add_test_case, submit_test, submit_verdict,
    )}  # fmt: skip
    return [available[name] for name in PHASE_TOOLS[c.phase]]


def build_records_server(collector: Collector) -> McpSdkServerConfig:
    return create_sdk_mcp_server(name="qa", version="0.1.0", tools=build_tools(collector))
