"""Validation of the record tools the model calls."""

from typing import Any

from qa_agent.records import PHASE_TOOLS, Collector, build_tools


def tools(collector: Collector) -> dict[str, Any]:
    return {t.name: t for t in build_tools(collector)}


DEFECT = {
    "feature_id": "cart",
    "title": "Kod działa dwa razy",
    "severity": "critical",
    "steps": ["Zastosuj kod dwa razy"],
    "expected": "45,00 zł",
    "actual": "40,50 zł",
    "requirement_refs": ["US-3.2"],
    "oracle": "requirement",
}
CASE = {
    "feature_id": "cart",
    "title": "t",
    "kind": "boundary",
    "priority": "P1",
    "steps": ["s"],
    "expected": "e",
    "requirement_refs": ["US-3.2"],
    "oracle": "requirement",
}


def test_each_phase_gets_only_its_tools() -> None:
    for phase, names in PHASE_TOOLS.items():
        assert sorted(tools(Collector(phase=phase))) == sorted(names)
    assert "report_defect" not in tools(Collector(phase="verify"))
    assert "add_test_case" not in tools(Collector(phase="author"))
    assert "record_requirement" in tools(Collector(phase="discover"))
    assert "record_journey" in tools(Collector(phase="journeys"))


async def test_defect_needs_evidence() -> None:
    c = Collector(phase="explore")
    report = tools(c)["report_defect"].handler
    assert (await report(DEFECT)).get("is_error")
    assert not (await report({**DEFECT, "action_ids": ["a-cart-001"]})).get("is_error")
    assert c.defects[0].id.startswith("D-")
    no_refs = {**DEFECT, "action_ids": ["a-cart-001"], "requirement_refs": []}
    assert (await report(no_refs)).get("is_error")  # oracle=requirement needs the requirement
    assert not (await report({**no_refs, "oracle": "inferred"})).get("is_error")


async def test_test_case_ids_are_assigned_per_feature_and_checked() -> None:
    c = Collector(phase="plan", known_features={"cart"}, known_requirements={"US-3.2"}, existing_cases={"TC-cart-02"})
    add = tools(c)["add_test_case"].handler
    await add(CASE)
    await add(CASE)
    assert [x.id for x in c.test_cases] == ["TC-cart-01", "TC-cart-03"]  # TC-cart-02 exists in the baseline
    assert (await add({**CASE, "feature_id": "nope"})).get("is_error")
    assert (await add({**CASE, "priority": "P0"})).get("is_error")


async def test_test_cases_trace_to_known_requirements_and_state_their_oracle() -> None:
    c = Collector(phase="plan", known_features={"cart"}, known_requirements={"US-3.2"})
    add = tools(c)["add_test_case"].handler
    assert "US-3.2" in (await add({**CASE, "requirement_refs": ["US-3"]}))["content"][0]["text"]
    assert (await add({**CASE, "requirement_refs": []})).get("is_error")  # requirement oracle without refs
    assert (await add({**CASE, "requirement_refs": [], "oracle": "observed"})).get("is_error")  # no note
    assert not (await add({**CASE, "requirement_refs": [], "oracle": "observed", "oracle_note": "UI"})).get("is_error")
    t = tools(c)
    assert (await t["exclude_requirement"].handler({"requirement_id": "US-9", "reason": "x"})).get("is_error")
    assert not (await t["exclude_requirement"].handler({"requirement_id": "US-3.2", "reason": "płatności"})).get(
        "is_error"
    )
    assert (await t["retire_test_case"].handler({"case_id": "TC-cart-01", "reason": "x"})).get("is_error")


async def test_requirements_journeys_and_questions() -> None:
    c = Collector(phase="discover")
    t = tools(c)
    await t["record_requirement"].handler({"id": "US-3.2", "title": "Kod raz", "text": "Tylko raz"})
    await t["record_requirement"].handler({"id": "US-3.2", "title": "Kod raz", "text": "Tylko raz na zamówienie"})
    assert [(r.id, r.text) for r in c.requirements] == [("US-3.2", "Tylko raz na zamówienie")]
    assert (await t["record_requirement"].handler({"id": "bad id!", "title": "x", "text": "y"})).get("is_error")
    question = {"question": "Czy kody się sumują?", "assumption": ""}
    assert (await t["ask_question"].handler(question)).get("is_error")
    assert not (await t["ask_question"].handler({**question, "assumption": "Nie"})).get("is_error")
    journey = {"id": "journey-buy", "name": "Zakup", "description": "d", "spans": ["cart", "checkout"]}
    assert (await t["record_feature"].handler({**journey, "kind": "journey"})).get("is_error")

    j = Collector(phase="journeys", known_features={"cart", "checkout"})
    record = tools(j)["record_journey"].handler
    assert (await record({**journey, "spans": ["cart"]})).get("is_error")
    assert (await record({**journey, "spans": ["cart", "nope"]})).get("is_error")
    assert (await record({**journey, "id": "cart"})).get("is_error")
    assert not (await record({**journey, "kind": "feature"})).get("is_error")
    assert j.features[0].kind == "journey"


async def test_maintenance_regression_needs_a_reported_defect() -> None:
    c = Collector(phase="maintain", allowed_cases={"TC-cart-01"})
    t = tools(c)
    entry = {"file": "test_cart.py", "classification": "regression", "summary": "Kod znów działa dwa razy"}
    assert (await t["record_maintenance"].handler(entry)).get("is_error")
    result = await t["report_defect"].handler({**DEFECT, "test": "test_cart.py::test_once"})
    defect_id = c.defects[0].id
    assert defect_id in result["content"][0]["text"]
    assert not (await t["record_maintenance"].handler({**entry, "defect_id": defect_id})).get("is_error")
    ui = {"file": "test_cart.py", "classification": "ui_change", "summary": "Nowa etykieta"}
    assert not (await t["record_maintenance"].handler(ui)).get("is_error")


async def test_fix_session_may_resubmit_a_failing_test() -> None:
    c = Collector(phase="fix", allowed_cases={"TC-cart-01"})
    script = {"feature_id": "cart", "file": "test_cart.py", "case_ids": ["TC-cart-01"], "status": "failing_defect"}
    assert not (await tools(c)["submit_test"].handler(script)).get("is_error")


async def test_submit_test_rules() -> None:
    c = Collector(phase="author", allowed_cases={"TC-cart-01"})
    t = tools(c)
    script = {"feature_id": "cart", "file": "tests/test_cart.py", "case_ids": ["TC-cart-01"], "status": "passing"}
    assert (await t["submit_test"].handler({**script, "case_ids": ["TC-x-01"]})).get("is_error")
    assert (await t["submit_test"].handler({**script, "file": "cart.py"})).get("is_error")
    assert (await t["submit_test"].handler({**script, "status": "failing_defect"})).get("is_error")
    await t["report_defect"].handler({**DEFECT, "test": "test_cart.py::test_once"})
    assert not (await t["submit_test"].handler({**script, "status": "failing_defect"})).get("is_error")
    assert c.scripts[0].file == "test_cart.py"


async def test_verdict_once_with_evidence() -> None:
    c = Collector(phase="verify", defect_under_test="D-1")
    submit = tools(c)["submit_verdict"].handler
    base = {"status": "confirmed", "summary": "ok", "severity": "major"}
    assert (await submit(base)).get("is_error")
    assert (await submit({**base, "status": "unverified"})).get("is_error")
    assert not (await submit({**base, "reproduction": ["a"], "action_ids": ["a-v-001"]})).get("is_error")
    assert (await submit({**base, "status": "not_reproducible"})).get("is_error")
    assert c.verdicts[0].defect_id == "D-1"


async def test_coverage_gaps_need_a_reason_and_features_are_replaced() -> None:
    c = Collector(phase="discover")
    t = tools(c)
    assert (await t["record_coverage"].handler({"area": "admin", "outcome": "blocked"})).get("is_error")
    feature = {"id": "cart", "name": "Koszyk", "description": "d"}
    await t["record_feature"].handler(feature)
    await t["record_feature"].handler({**feature, "risk": "high"})
    assert [(f.id, f.risk) for f in c.features] == [("cart", "high")]
    assert (await t["record_feature"].handler({**feature, "id": "Bad Id"})).get("is_error")
