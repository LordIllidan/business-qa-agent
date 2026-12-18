"""Operator review, budget, export and trend (no LLM, no browser)."""

import csv
import io
import json
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from test_graph import FakeSandbox, engagement, fake_runner, run_graph  # noqa: F401 - fixture re-export

from qa_agent.budget import Budget
from qa_agent.cli import _apply_review
from qa_agent.config import Engagement, Settings
from qa_agent.export import export_run
from qa_agent.graph import build_graph
from qa_agent.records import Collector
from qa_agent.review import ReviewError, apply_review, review_template
from qa_agent.session import SessionSpec
from qa_agent.state import SessionLog
from qa_agent.trace import active_cases, cases_to_review
from qa_agent.trend import write_trend

REVIEW = """
answers:
  Q1: "Tak, kody się sumują do 20%"
cases:
  TC-cart-02: drop
  TC-orders-01: confirm
  TC-cart-01: ""
edit:
  TC-cart-01:
    priority: P2
    expected: "Drugie użycie kodu pokazuje komunikat"
exclude:
  US-6.1: wymaga konta administratora w innym środowisku
add:
  - feature_id: orders
    title: "Lista zamówień po zakupie"
    kind: happy-path
    priority: P1
    steps: ["Kup kubek", "Otwórz zamówienia"]
    expected: "Zamówienie jest na liście"
    requirement_refs: [US-2.1]
notes: "Nie usuwaj produktów w panelu admina."
"""


async def test_review_yaml_is_applied_on_resume(tmp_path: Path, engagement: Engagement) -> None:  # noqa: F811
    calls: list[SessionSpec] = []
    authored: dict[str, set[str]] = {}
    delegate = fake_runner(calls)

    async def runner(spec: SessionSpec, c: Collector) -> SessionLog:
        if spec.phase == "author":
            calls.append(spec)
            authored[spec.label] = set(c.allowed_cases)
            return SessionLog(phase="author", label=spec.label)
        return await delegate(spec, c)

    settings = Settings(out_dir=tmp_path, sandbox_token="x" * 16)
    app = build_graph(settings, engagement, runner, FakeSandbox()).compile(
        checkpointer=InMemorySaver(), interrupt_after=["plan"]
    )
    config = {"configurable": {"thread_id": "rv"}}
    await app.ainvoke({"run_id": "rv"}, config)
    snapshot = await app.aget_state(config)
    template = review_template(snapshot.values, "rv")
    assert 'Q1: ""   # Czy kody się sumują?' in template
    assert "TC-orders-01" in template and "[oracle: inferred]" in template
    import yaml

    assert yaml.safe_load(template)["cases"]["TC-cart-01"] == ""  # the template itself is valid and a no-op

    run_dir = tmp_path / "rv"
    run_dir.mkdir(exist_ok=True)
    (run_dir / "review.yaml").write_text(REVIEW, encoding="utf-8")
    assert await _apply_review(app, config, snapshot, run_dir)
    assert (run_dir / "review.applied.yaml").exists() and not (run_dir / "review.yaml").exists()

    await app.ainvoke(None, config)
    state = (await app.aget_state(config)).values
    assert authored == {"author-cart": {"TC-cart-01"}, "author-orders": {"TC-orders-03"}}
    author_prompt = next(c.prompt for c in calls if c.label == "author-cart")
    assert "OPERATOR ANSWER: Tak, kody się sumują do 20%" in author_prompt
    assert "Nie usuwaj produktów" in author_prompt
    cases = {c["id"]: c for c in active_cases(state)}
    assert "TC-cart-02" not in cases
    assert cases["TC-cart-01"]["priority"] == "P2" and cases["TC-cart-01"]["reviewed"]
    assert cases["TC-orders-03"]["oracle"] == "requirement"
    assert not cases_to_review(state)  # TC-orders-01 was confirmed
    scope = (run_dir / "test-scope.md").read_text(encoding="utf-8")
    assert "Odpowiedź operatora: Tak, kody się sumują" in scope
    assert "wymaga konta administratora" in scope


def test_invalid_review_lists_every_error() -> None:
    state = {
        "features": [{"id": "cart", "name": "Cart", "description": ""}],
        "requirements": [{"id": "US-1", "title": "t", "text": "x"}],
        "questions": [{"phase": "plan", "question": "?", "assumption": "a"}],
        "test_cases": [
            {
                "id": "TC-cart-01",
                "feature_id": "cart",
                "title": "t",
                "kind": "negative",
                "priority": "P1",
                "steps": ["s"],
                "expected": "e",
                "oracle": "requirement",
                "requirement_refs": ["US-1"],
            }
        ],
    }
    bad = """
answers: {Q7: "x"}
cases: {TC-cart-01: maybe, TC-nope-01: drop}
edit: {TC-cart-01: {id: X}}
exclude: {US-9: reason, US-1: ""}
add: [{feature_id: nope, title: t}]
"""
    with pytest.raises(ReviewError) as info:
        apply_review(state, bad)
    text = "\n".join(info.value.errors)
    for fragment in ("answers.Q7", "maybe", "TC-nope-01", "cannot be edited", "US-9", "give the reason", "nope"):
        assert fragment in text
    update, summary = apply_review(state, "cases: {TC-cart-01: manual}")
    assert update["test_cases"][0]["automate"] is False and summary == ["manual TC-cart-01"]


def test_budget_shares_are_reserved_between_parallel_sessions() -> None:
    budget = Budget(1.0, slots=2)
    first, second = budget.acquire(), budget.acquire()
    assert first and second and first[1] == 0.5 and second[1] == 0.5
    assert budget.acquire() is None  # everything is reserved
    budget.release(first[0], 0.1)
    third = budget.acquire()
    assert third and third[1] == pytest.approx(0.4)
    assert Budget(None).acquire()[1] is None


async def test_budget_skips_sessions_once_exhausted(tmp_path: Path, engagement: Engagement) -> None:  # noqa: F811
    calls: list[SessionSpec] = []
    settings = Settings(out_dir=tmp_path, sandbox_token="x" * 16, budget_usd=0.08)
    app = build_graph(settings, engagement, fake_runner(calls), FakeSandbox()).compile(checkpointer=InMemorySaver())
    final = await app.ainvoke({"run_id": "rb", "budget_usd": 0.08}, {"configurable": {"thread_id": "rb"}})
    assert calls[0].budget_usd == pytest.approx(0.08)  # the SDK gets the session's share as max_budget_usd
    assert len(calls) == 4  # 0.01 per session; skipped once less than $0.05 remains
    skipped = [s for s in final["sessions"] if s["stop_reason"] == "budget"]
    assert skipped and all(s["is_error"] for s in skipped)
    report = (tmp_path / "rb" / "report.md").read_text(encoding="utf-8")
    assert "$0.04 / budżet $0.08" in report and "pominięte sesje (wyczerpany budżet)" in report


async def test_export_writes_xray_testrail_and_jira_files(tmp_path: Path, engagement: Engagement) -> None:  # noqa: F811
    await run_graph(tmp_path, engagement, fake_runner([]), FakeSandbox(), "rx")
    run_dir = tmp_path / "rx"
    junit = run_dir / "results" / "20261218T100000-stability-ab12"
    junit.mkdir(parents=True)
    (junit / "junit.xml").write_text("<testsuites/>", encoding="utf-8")
    results = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    out = export_run(run_dir, results, "SHOP")

    xray = json.loads((out / "xray-tests.json").read_text(encoding="utf-8"))
    assert len(xray) == 4 and xray[0]["fields"]["project"] == {"key": "SHOP"}
    assert xray[0]["fields"]["summary"].startswith("TC-cart-01 ") and xray[0]["steps"][-1]["result"] == "Suma 45,00 zł"
    assert "Automated by: test_cart.py" in xray[0]["fields"]["description"]
    rows = list(csv.DictReader(io.StringIO((out / "testrail-cases.csv").read_text(encoding="utf-8"))))
    assert rows[0]["ID"] == "TC-cart-01" and rows[0]["Steps"].startswith("1. ") and rows[0]["References"] == "US-3.2"
    jira = json.loads((out / "jira-defects.json").read_text(encoding="utf-8"))["issueUpdates"]
    assert len(jira) == 1 and jira[0]["fields"]["priority"] == {"name": "High"}
    assert "h3. Expected\n45,00 zł" in jira[0]["fields"]["description"]
    assert (out / "junit" / "junit.xml").exists()
    assert "projectKey=SHOP" in (out / "README.md").read_text(encoding="utf-8")


def _results(path: Path, run_id: str, generated: str, statuses: dict[str, str]) -> None:
    path.mkdir(parents=True)
    tests = [{"id": t, "status": s} for t, s in statuses.items()]
    results = {
        "run_id": run_id,
        "application": "demo",
        "generated": generated,
        "stability": {"tests": tests},
        "defects": [],
        "sessions": [{"cost_usd": 1.5}],
    }
    (path / "results.json").write_text(json.dumps(results), encoding="utf-8")


def test_trend_lists_runs_and_regressions_with_status_changes(tmp_path: Path) -> None:
    _results(tmp_path / "a", "a", "2026-12-01T10:00:00+00:00", {"t::one": "passing", "t::two": "failing"})
    regression = {"tests": [{"id": "t::one", "status": "failing"}, {"id": "t::two", "status": "passing"}]}
    (tmp_path / "a" / "regression-20261205T080000.json").write_text(json.dumps(regression), encoding="utf-8")
    apps = write_trend(tmp_path)
    assert [e["kind"] for e in apps["demo"]] == ["run", "regress"]
    trend = (tmp_path / "trend.md").read_text(encoding="utf-8")
    assert "+1 red, 1 fixed" in trend and "newly failing: `t::one`" in trend and "$1.50" in trend


def test_browsers_and_mobile_reach_the_prompt_and_the_report(tmp_path: Path) -> None:
    from qa_agent.report import write_report

    eng = Engagement.model_validate(
        {
            "name": "x",
            "targets": [{"url": "http://shop/"}],
            "browsers": ["chromium", "firefox"],
            "mobile_device": "iPhone 13",
        }
    )
    prompt = eng.to_prompt()
    assert "runs in: chromium, firefox, mobile: iPhone 13" in prompt and "browser_device(device='iPhone 13')" in prompt
    tests = [
        {
            "id": "tests/test_a.py::test_x[chromium]",
            "status": "passing",
            "variant": "chromium",
            "outcomes": ["passed"],
            "cases": [],
        },
        {
            "id": "tests/test_a.py::test_x[firefox]",
            "status": "failing",
            "variant": "firefox",
            "outcomes": ["failed"],
            "cases": [],
        },
        {
            "id": "tests/test_a.py::test_x[chromium-mobile]",
            "status": "passing",
            "variant": "chromium-mobile",
            "outcomes": ["passed"],
            "cases": [],
        },
    ]
    write_report(tmp_path, {"run_id": "v", "stability": {"tests": tests}}, eng)
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "| Przeglądarki | chromium: 1/1, chromium-mobile: 1/1, firefox: 0/1 stabilne |" in report
