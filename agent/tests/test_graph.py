"""End-to-end graph test with a fake session runner and sandbox (no LLM, no browser)."""

import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from qa_agent.config import Engagement, Settings
from qa_agent.graph import build_graph, context_text, dedupe_defects, features_of
from qa_agent.records import Collector
from qa_agent.session import SessionSpec
from qa_agent.state import Defect, Feature, Note, ScopeDoc, SessionLog, TestCase, TestScript, Verdict


@pytest.fixture
def engagement() -> Engagement:
    return Engagement.model_validate(
        {
            "name": "demo",
            "targets": [{"url": "http://shop:8080/"}],
            "accounts": [{"role": "customer", "username": "anna@example.test", "password_env": "X"}],
        }
    )


class FakeSandbox:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    async def activate(self, run_id: str) -> dict[str, Any]:
        self.calls.append(("activate", run_id))
        return {"run_id": run_id}

    async def stability(self, repeat: int) -> dict[str, Any]:
        self.calls.append(("stability", repeat))
        return {
            "repeat": repeat,
            "tests": [
                {
                    "id": "tests/test_cart.py::test_once",
                    "status": "failing",
                    "outcomes": ["failed"] * repeat,
                    "cases": ["TC-cart-01"],
                },
                {
                    "id": "tests/test_cart.py::test_add",
                    "status": "passing",
                    "outcomes": ["passed"] * repeat,
                    "cases": ["TC-cart-02"],
                },
            ],
        }


def feature(fid: str, risk: str = "medium", rules: list[str] | None = None) -> Feature:
    return Feature(id=fid, name=fid.title(), description=f"{fid} feature", risk=risk, business_rules=rules or [])


def fake_runner(calls: list[SessionSpec]):
    async def run(spec: SessionSpec, c: Collector) -> SessionLog:
        calls.append(spec)
        if spec.phase == "discover":
            c.features += [feature("cart", "high"), feature("orders", "low")]
            c.notes.append(Note(phase="discover", title="login", body="POST /login with e-mail"))
        elif spec.label == "explore-cart":
            c.features.append(feature("cart", "high", ["RABAT10 once per order"]))
        elif spec.phase == "plan":
            assert c.known_features == {"cart", "orders"}
            c.scope_doc = ScopeDoc(objective="Koszyk i zamówienia", in_scope=["cart", "orders"], risks=["rabaty"])
            for title, kind in (("Kod rabatowy raz", "negative"), ("Dodanie produktu", "happy-path")):
                c.test_cases.append(
                    TestCase(
                        id=c.next_case_id("cart"),
                        feature_id="cart",
                        title=title,
                        kind=kind,
                        priority="P1",
                        steps=["Zaloguj", "Dodaj kubek"],
                        expected="Suma 45,00 zł",
                    )
                )
            c.test_cases.append(
                TestCase(
                    id=c.next_case_id("orders"),
                    feature_id="orders",
                    title="Wydruk faktury",
                    kind="happy-path",
                    priority="P3",
                    steps=["Drukuj"],
                    expected="PDF",
                    automate=False,
                )
            )
        elif spec.phase == "author":
            assert c.allowed_cases == {"TC-cart-01", "TC-cart-02"}
            for _ in range(2):  # duplicate on purpose
                c.defects.append(
                    Defect(
                        id=f"D-{len(c.defects)}",
                        phase="author",
                        feature_id="cart",
                        case_id="TC-cart-01",
                        title="Kod RABAT10 działa wielokrotnie",
                        severity="critical",
                        steps=["Zastosuj kod dwa razy"],
                        expected="45,00 zł",
                        actual="40,50 zł",
                        test="test_cart.py::test_once",
                    )
                )
            c.scripts.append(
                TestScript(
                    feature_id="cart",
                    file="test_cart.py",
                    case_ids=["TC-cart-01", "TC-cart-02"],
                    status="failing_defect",
                )
            )
        elif spec.phase == "verify":
            c.verdicts.append(
                Verdict(
                    defect_id=c.defect_under_test or "",
                    status="confirmed",
                    summary="Odtworzono.",
                    severity="critical",
                    reproduction=["Zastosuj kod dwa razy"],
                    action_ids=["a-verify-001"],
                )
            )
        return SessionLog(phase=spec.phase, label=spec.label, turns=3, cost_usd=0.01)

    return run


async def test_pipeline_runs_all_phases(tmp_path: Path, engagement: Engagement) -> None:
    calls: list[SessionSpec] = []
    sandbox = FakeSandbox()
    settings = Settings(out_dir=tmp_path, sandbox_token="x" * 16, repeat=3)
    app = build_graph(settings, engagement, fake_runner(calls), sandbox).compile(checkpointer=InMemorySaver())
    final = await app.ainvoke({"run_id": "r1"}, {"configurable": {"thread_id": "r1"}})

    labels = [c.label for c in calls]
    assert labels[0] == "discover"
    assert labels[1:3] == ["explore-cart", "explore-orders"]  # high risk first
    assert labels[3] == "plan"
    assert "RABAT10 once per order" in calls[3].prompt  # exploration refined the feature
    assert "author-cart" in labels and "author-orders" not in labels  # only automatable cases
    assert sum(label.startswith("verify-") for label in labels) == 1  # deduplicated
    assert ("stability", 3) in sandbox.calls

    out = tmp_path / "r1"
    scope = (out / "test-scope.md").read_text(encoding="utf-8")
    assert "# Zakres testów: demo" in scope and "Koszyk i zamówienia" in scope
    assert "TC-cart-01: Kod rabatowy raz" in scope and "`suite/tests/test_cart.py`" in scope
    assert "ręczny" in scope  # the non-automated case
    defects = (out / "defects.md").read_text(encoding="utf-8")
    assert "**confirmed**" in defects and "a-verify-001" in defects
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "| Potwierdzone defekty | 1 |" in report and "czerwone" in report
    rows = list(csv.DictReader(io.StringIO((out / "test-cases.csv").read_text(encoding="utf-8"))))
    assert [r["id"] for r in rows] == ["TC-cart-01", "TC-cart-02", "TC-orders-01"]
    assert rows[0]["automated_by"] == "test_cart.py"
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert results["stability"]["repeat"] == 3
    assert final["report_dir"].endswith("r1")


async def test_review_scope_pauses_after_plan(tmp_path: Path, engagement: Engagement) -> None:
    calls: list[SessionSpec] = []
    settings = Settings(out_dir=tmp_path, sandbox_token="x" * 16)
    app = build_graph(settings, engagement, fake_runner(calls), FakeSandbox()).compile(
        checkpointer=InMemorySaver(), interrupt_after=["plan"]
    )
    config = {"configurable": {"thread_id": "r2"}}
    await app.ainvoke({"run_id": "r2"}, config)
    assert calls[-1].label == "plan"
    assert (await app.aget_state(config)).next

    await app.ainvoke(None, config)
    assert "author-cart" in [c.label for c in calls]
    assert not (await app.aget_state(config)).next


async def test_failed_sessions_do_not_abort_the_run(tmp_path: Path, engagement: Engagement) -> None:
    async def broken(spec: SessionSpec, c: Collector) -> SessionLog:
        raise RuntimeError("rate limited")

    sandbox = FakeSandbox()
    settings = Settings(out_dir=tmp_path, sandbox_token="x" * 16)
    app = build_graph(settings, engagement, broken, sandbox).compile(checkpointer=InMemorySaver())
    final = await app.ainvoke({"run_id": "r3"}, {"configurable": {"thread_id": "r3"}})
    assert all(s["is_error"] for s in final["sessions"])
    assert not any(call[0] == "stability" for call in sandbox.calls)  # no tests, no suite run
    assert "Agent nie zapisał zakresu" in (tmp_path / "r3" / "test-scope.md").read_text(encoding="utf-8")


async def test_verifier_without_verdict_marks_defect_unverified(tmp_path: Path, engagement: Engagement) -> None:
    calls: list[SessionSpec] = []
    inner = fake_runner(calls)

    async def runner(spec: SessionSpec, c: Collector) -> SessionLog:
        if spec.phase == "verify":
            return SessionLog(phase="verify", label=spec.label)
        return await inner(spec, c)

    settings = Settings(out_dir=tmp_path, sandbox_token="x" * 16)
    app = build_graph(settings, engagement, runner, FakeSandbox()).compile(checkpointer=InMemorySaver())
    final = await app.ainvoke({"run_id": "r4"}, {"configurable": {"thread_id": "r4"}})
    assert [v["status"] for v in final["verdicts"]] == ["unverified"]
    assert "Niezweryfikowane" in (tmp_path / "r4" / "report.md").read_text(encoding="utf-8")


def test_features_of_keeps_latest_record_and_sorts_by_risk() -> None:
    state = {
        "features": [feature("aa", "low").model_dump(), feature("bb").model_dump(), feature("aa", "high").model_dump()]
    }
    assert [(f["id"], f["risk"]) for f in features_of(state)] == [("aa", "high"), ("bb", "medium")]


def test_dedupe_defects_ignores_case_and_punctuation() -> None:
    base = {"feature_id": "cart", "title": "Kod działa wielokrotnie!", "id": "1"}
    assert len(dedupe_defects([base, {**base, "id": "2", "title": "kod  działa wielokrotnie"}])) == 1


def test_context_is_truncated() -> None:
    state = {"notes": [{"phase": "discover", "title": "n", "body": "x" * 500}]}
    assert context_text(state, limit=100).endswith("[truncated]")


def test_engagement_prompt_uses_placeholders_not_passwords(engagement: Engagement) -> None:
    text = engagement.to_prompt()
    assert "password=${secret:customer}" in text and "Base URL: http://shop:8080" in text
