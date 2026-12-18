"""End-to-end graph tests with a fake session runner and sandbox (no LLM, no browser)."""

import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from qa_agent.cli import baseline_input
from qa_agent.config import Engagement, Settings
from qa_agent.graph import build_graph, context_text, dedupe_defects, docs_diff, features_of, split_test_id
from qa_agent.records import Collector
from qa_agent.session import SessionSpec
from qa_agent.state import (
    Defect,
    Feature,
    Maintenance,
    Note,
    Question,
    Requirement,
    ScopeDoc,
    SessionLog,
    TestCase,
    TestScript,
    Verdict,
)


@pytest.fixture
def engagement() -> Engagement:
    return Engagement.model_validate(
        {
            "name": "demo",
            "targets": [{"url": "http://shop:8080/"}],
            "accounts": [
                {"role": "customer", "username": "anna@example.test", "password_env": "X"},
                {"role": "customer", "username": "jan@example.test", "password_env": "Y"},
            ],
            "reset": {"url": "/__reset", "token_env": "T"},
        }
    )


class FakeSandbox:
    def __init__(self, lint: dict[str, Any] | None = None, failing: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.lint_result = lint or {"tests": [], "findings": []}
        self.failing = failing

    async def activate(self, run_id: str, baseline: str | None = None) -> dict[str, Any]:
        self.calls.append(("activate", run_id))
        return {"run_id": run_id}

    async def reset(self) -> dict[str, Any]:
        self.calls.append(("reset", None))
        return {"status": 204}

    async def lint(self) -> dict[str, Any]:
        self.calls.append(("lint", None))
        return self.lint_result

    async def stability(self, repeat: int) -> dict[str, Any]:
        self.calls.append(("stability", repeat))
        if self.failing is not None and sum(c[0] == "stability" for c in self.calls) == 1:
            return {"repeat": repeat, "tests": self.failing}
        return {
            "repeat": repeat,
            "tests": [
                {
                    "id": "tests/test_cart.py::test_once[chromium]",
                    "status": "failing",
                    "outcomes": ["failed"] * repeat,
                    "cases": ["TC-cart-01"],
                },
                {
                    "id": "tests/test_cart.py::test_add[chromium]",
                    "status": "passing",
                    "outcomes": ["passed"] * repeat,
                    "cases": ["TC-cart-02"],
                },
            ],
        }


def feature(fid: str, risk: str = "medium", rules: list[str] | None = None, **extra: Any) -> Feature:
    return Feature(
        id=fid, name=fid.title(), description=f"{fid} feature", risk=risk, business_rules=rules or [], **extra
    )


def case(c: Collector, feature_id: str, title: str, refs: list[str], oracle: str = "requirement", **extra: Any):
    return TestCase(
        id=c.next_case_id(feature_id),
        feature_id=feature_id,
        title=title,
        kind=extra.pop("kind", "happy-path"),
        priority="P1",
        steps=["Zaloguj", "Dodaj kubek"],
        expected="Suma 45,00 zł",
        requirement_refs=refs,
        oracle=oracle,
        oracle_note="" if oracle == "requirement" else "tak działa aplikacja",
        **extra,
    )


def fake_runner(calls: list[SessionSpec], plan_covers_all: bool = True):
    async def run(spec: SessionSpec, c: Collector) -> SessionLog:
        calls.append(spec)
        if spec.phase == "discover":
            c.requirements += [
                Requirement(id="US-3.2", title="Kod raz", text="Kod można zastosować tylko raz"),
                Requirement(id="US-2.1", title="Dodanie", text="Dodanie produktu zwiększa ilość o 1"),
                Requirement(id="US-6.1", title="Panel", text="Admin widzi zamówienia"),
            ]
            c.features += [feature("cart", "high"), feature("orders", "low")]
            c.notes.append(Note(phase="discover", title="login", body="POST /login with e-mail"))
        elif spec.label == "explore-cart":
            c.features.append(feature("cart", "high", ["[US-3.2] RABAT10 once per order"]))
            c.questions.append(
                Question(phase="explore", feature_id="cart", question="Czy kody się sumują?", assumption="Nie")
            )
        elif spec.phase == "journeys":
            assert c.known_features == {"cart", "orders"}
            c.features.append(feature("journey-purchase", "high", kind="journey", spans=["cart", "orders"]))
        elif spec.label == "plan":
            assert c.known_features == {"cart", "orders", "journey-purchase"}
            assert c.known_requirements == {"US-3.2", "US-2.1", "US-6.1"}
            c.scope_doc = ScopeDoc(objective="Koszyk i zamówienia", in_scope=["cart", "orders"], risks=["rabaty"])
            c.test_cases.append(case(c, "cart", "Kod rabatowy raz", ["US-3.2"], kind="negative"))
            c.test_cases.append(case(c, "cart", "Dodanie produktu", ["US-2.1"]))
            c.test_cases.append(case(c, "orders", "Wydruk faktury", [], oracle="inferred", automate=False))
            if plan_covers_all:
                c.test_cases.append(case(c, "orders", "Panel admina", ["US-6.1"], automate=False))
        elif spec.label == "plan-gaps":
            assert "[US-6.1] Panel" in spec.prompt and "[US-3.2] Kod raz" not in spec.prompt
            c.test_cases.append(case(c, "orders", "Panel admina", ["US-6.1"], automate=False))
        elif spec.phase == "author":
            assert c.allowed_cases == {"TC-cart-01", "TC-cart-02"}
            assert "account id customer," in spec.prompt  # lane 0 of the pool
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
                        requirement_refs=["US-3.2"],
                        oracle="requirement",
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
        elif spec.phase == "fix":
            c.scripts.append(
                TestScript(feature_id="cart", file="test_cart.py", case_ids=["TC-cart-01"], status="failing_defect")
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


async def run_graph(tmp_path: Path, engagement: Engagement, runner, sandbox, run_id: str = "r1"):
    settings = Settings(out_dir=tmp_path, sandbox_token="x" * 16, repeat=3)
    app = build_graph(settings, engagement, runner, sandbox).compile(checkpointer=InMemorySaver())
    return await app.ainvoke({"run_id": run_id}, {"configurable": {"thread_id": run_id}})


async def test_pipeline_runs_all_phases(tmp_path: Path, engagement: Engagement) -> None:
    calls: list[SessionSpec] = []
    sandbox = FakeSandbox()
    final = await run_graph(tmp_path, engagement, fake_runner(calls), sandbox)

    labels = [c.label for c in calls]
    assert labels[0] == "discover"
    assert labels[1:3] == ["explore-cart", "explore-orders"]  # high risk first
    assert labels[3:5] == ["journeys", "plan"]
    assert "plan-gaps" not in labels  # every requirement got a case
    assert "[US-3.2] RABAT10 once per order" in calls[4].prompt  # exploration refined the feature
    assert "account id customer-2" in calls[2].prompt  # the second parallel session uses the second account
    assert "author-cart" in labels and "author-orders" not in labels  # only automatable cases
    assert not any(label.startswith("fix-") for label in labels)  # lint was clean
    assert sum(label.startswith("verify-") for label in labels) == 1  # deduplicated
    assert [c[0] for c in sandbox.calls].count("reset") == 2  # before the run and before the final suite run
    assert ("stability", 3) in sandbox.calls

    out = tmp_path / "r1"
    scope = (out / "test-scope.md").read_text(encoding="utf-8")
    assert "# Zakres testów: demo" in scope and "Koszyk i zamówienia" in scope
    assert "TC-cart-01: Kod rabatowy raz" in scope and "`suite/tests/test_cart.py`" in scope
    assert "ręczny" in scope  # the non-automated case
    assert "## Śledzenie wymagań" in scope and "niespełnione" in scope and "tylko ręczne" in scope
    assert "## Pytania do analityka" in scope and "Czy kody się sumują?" in scope
    assert "## Przypadki do potwierdzenia" in scope and "TC-orders-01" in scope
    app_map = (out / "app-map.md").read_text(encoding="utf-8")
    assert "# Ścieżki end-to-end" in app_map and "`cart` → `orders`" in app_map
    defects = (out / "defects.md").read_text(encoding="utf-8")
    assert "**confirmed**" in defects and "a-verify-001" in defects
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "| Potwierdzone defekty | 1 |" in report and "czerwone" in report
    assert "| Wymagania | 3/3 pokryte, 1 spełnione |" in report
    rows = list(csv.DictReader(io.StringIO((out / "test-cases.csv").read_text(encoding="utf-8"))))
    assert [r["id"] for r in rows] == ["TC-cart-01", "TC-cart-02", "TC-orders-01", "TC-orders-02"]
    assert rows[0]["automated_by"] == "test_cart.py" and rows[2]["oracle"] == "inferred"
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert results["stability"]["repeat"] == 3
    assert {r["requirement"]["id"]: r["status"] for r in results["traceability"]} == {
        "US-3.2": "failing",
        "US-2.1": "passing",
        "US-6.1": "manual",
    }
    assert final["report_dir"].endswith("r1")


async def test_uncovered_requirements_get_a_second_planning_pass(tmp_path: Path, engagement: Engagement) -> None:
    calls: list[SessionSpec] = []
    final = await run_graph(tmp_path, engagement, fake_runner(calls, plan_covers_all=False), FakeSandbox())
    labels = [c.label for c in calls]
    assert labels[labels.index("plan") + 1] == "plan-gaps"
    assert [c["id"] for c in final["test_cases"]][-1] == "TC-orders-02"  # ids continue across sessions
    assert final["scope_doc"]["objective"] == "Koszyk i zamówienia"


async def test_lint_errors_send_the_file_back_to_a_fix_session(tmp_path: Path, engagement: Engagement) -> None:
    calls: list[SessionSpec] = []
    marker_test = {
        "id": "tests/test_cart.py::test_add",
        "file": "tests/test_cart.py",
        "name": "test_add",
        "cases": ["TC-cart-02", "TC-nope-01"],
    }
    sleep = {
        "file": "tests/test_cart.py",
        "test": "test_once",
        "line": 9,
        "rule": "sleep",
        "severity": "error",
        "message": "time.sleep",
    }
    nth = {**sleep, "test": "test_add", "rule": "nth", "severity": "warning", "message": ".first"}
    lint = {"tests": [marker_test], "findings": [sleep, nth]}
    final = await run_graph(tmp_path, engagement, fake_runner(calls), FakeSandbox(lint=lint))
    fixes = [c for c in calls if c.phase == "fix"]
    assert [c.label for c in fixes] == ["fix-test_cart"]
    assert "time.sleep" in fixes[0].prompt and "unknown-case" in fixes[0].prompt
    assert final["lint"]["errors"] == 2 and final["lint"]["warnings"] == 1  # still failing in the fake
    assert "`unknown-case`" in (tmp_path / "r1" / "report.md").read_text(encoding="utf-8")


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
    final = await run_graph(tmp_path, engagement, broken, sandbox, "r3")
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

    final = await run_graph(tmp_path, engagement, runner, FakeSandbox(), "r4")
    assert [v["status"] for v in final["verdicts"]] == ["unverified"]
    assert "Niezweryfikowane" in (tmp_path / "r4" / "report.md").read_text(encoding="utf-8")


async def test_incremental_run_triages_failing_tests_and_automates_only_new_cases(
    tmp_path: Path, engagement: Engagement
) -> None:
    calls: list[SessionSpec] = []
    await run_graph(tmp_path, engagement, fake_runner(calls), FakeSandbox(), "base")
    (tmp_path / "base" / "docs-snapshot").mkdir()
    (tmp_path / "base" / "docs-snapshot" / "req.md").write_text("Kod raz\n", encoding="utf-8")
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "req.md").write_text("Kod dwa razy\n", encoding="utf-8")

    calls.clear()
    failing = [
        {
            "id": "tests/test_cart.py::test_add[chromium]",
            "status": "failing",
            "outcomes": ["failed"],
            "cases": ["TC-cart-02"],
            "message": "locator not found",
        }
    ]

    async def runner(spec: SessionSpec, c: Collector) -> SessionLog:
        calls.append(spec)
        if spec.phase == "maintain":
            assert c.allowed_cases == {"TC-cart-01", "TC-cart-02"}
            assert "-Kod raz" in spec.prompt and "+Kod dwa razy" in spec.prompt  # the documents' diff
            c.maintenance.append(
                Maintenance(
                    phase="maintain",
                    file="test_cart.py",
                    test="test_add",
                    classification="ui_change",
                    summary="Przycisk ma nową nazwę",
                )
            )
            # Re-submitted with only the case it touched: the other case must stay automated.
            c.scripts.append(
                TestScript(feature_id="cart", file="test_cart.py", case_ids=["TC-cart-02"], status="passing")
            )
        elif spec.phase == "discover":
            assert "## Incremental run" in spec.prompt
            c.features.append(feature("wishlist", "medium", change="new"))
        elif spec.label == "plan":
            assert "TC-cart-01" in spec.prompt  # existing cases are listed
            assert c.next_case_id("cart") == "TC-cart-03"
            c.test_cases.append(case(c, "wishlist", "Dodanie do listy", [], oracle="observed"))
        elif spec.phase == "author":
            assert c.allowed_cases == {"TC-wishlist-01"}
        return SessionLog(phase=spec.phase, label=spec.label)

    settings = Settings(out_dir=tmp_path, sandbox_token="x" * 16, docs_dir=docs)
    app = build_graph(settings, engagement, runner, FakeSandbox(failing=failing)).compile(checkpointer=InMemorySaver())
    final = await app.ainvoke(baseline_input("next", tmp_path / "base"), {"configurable": {"thread_id": "next"}})

    labels = [c.label for c in calls]
    assert labels[0] == "maintain-test_cart"
    assert "explore-wishlist" in labels and "explore-cart" not in labels  # only new/changed features
    assert labels.count("plan") == 1 and "author-wishlist" in labels and "author-cart" not in labels
    assert final["baseline"]["failing"][0]["id"].startswith("tests/test_cart.py")
    report = (tmp_path / "next" / "report.md").read_text(encoding="utf-8")
    assert "## Utrzymanie zestawu" in report and "ui_change" in report
    assert "| Przebieg bazowy | `base`: 1 testy czerwone na starcie |" in report


def test_features_of_keeps_latest_record_and_sorts_by_risk() -> None:
    state = {
        "features": [
            feature("aa", "low").model_dump(),
            feature("bb").model_dump(),
            feature("aa", "high").model_dump(),
            feature("cc", change="removed").model_dump(),
        ]
    }
    assert [(f["id"], f["risk"]) for f in features_of(state)] == [("aa", "high"), ("bb", "medium")]


def test_dedupe_defects_ignores_case_and_punctuation() -> None:
    base = {"feature_id": "cart", "title": "Kod działa wielokrotnie!", "id": "1"}
    assert len(dedupe_defects([base, {**base, "id": "2", "title": "kod  działa wielokrotnie"}])) == 1


def test_context_is_truncated() -> None:
    state = {"notes": [{"phase": "discover", "title": "n", "body": "x" * 500}]}
    assert context_text(state, limit=100).endswith("[truncated]")


def test_split_test_id_and_docs_diff(tmp_path: Path) -> None:
    assert split_test_id("tests/test_cart.py::test_once[chromium]") == ("test_cart.py", "test_once")
    assert split_test_id("test_cart.py::test_once") == ("test_cart.py", "test_once")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "r.md").write_text("x\n", encoding="utf-8")
    (tmp_path / "b" / "r.md").write_text("x\n", encoding="utf-8")
    assert docs_diff(tmp_path / "a", tmp_path / "b") == ""
    assert docs_diff(tmp_path / "missing", tmp_path / "b").startswith("--- baseline/r.md")


def test_engagement_prompt_uses_placeholders_not_passwords(engagement: Engagement) -> None:
    text = engagement.to_prompt()
    assert "password=${secret:customer}" in text and "Base URL: http://shop:8080" in text
    assert "password=${secret:customer-2}" in text


def test_account_pool_lanes(engagement: Engagement) -> None:
    assert [a.id for a in engagement.accounts] == ["customer", "customer-2"]
    assert engagement.lane(0)["customer"].username == "anna@example.test"
    assert engagement.lane(3)["customer"].username == "jan@example.test"
    assert engagement.max_parallel_lanes() == 2
    assert 'accounts={"customer": "customer-2"}' in engagement.lane_prompt(1)
    with pytest.raises(ValueError, match="duplicate"):
        Engagement.model_validate(
            {
                "name": "x",
                "targets": [{"url": "http://a"}],
                "accounts": [{"role": "a", "username": "u"}, {"role": "b", "username": "v", "id": "a"}],
            }
        )
