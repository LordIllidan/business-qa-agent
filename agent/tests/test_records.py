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
}


def test_each_phase_gets_only_its_tools() -> None:
    for phase, names in PHASE_TOOLS.items():
        assert sorted(tools(Collector(phase=phase))) == sorted(names)
    assert "report_defect" not in tools(Collector(phase="verify"))
    assert "add_test_case" not in tools(Collector(phase="author"))


async def test_defect_needs_evidence() -> None:
    c = Collector(phase="explore")
    report = tools(c)["report_defect"].handler
    assert (await report(DEFECT)).get("is_error")
    assert not (await report({**DEFECT, "action_ids": ["a-cart-001"]})).get("is_error")
    assert c.defects[0].id.startswith("D-")


async def test_test_case_ids_are_assigned_per_feature_and_checked() -> None:
    c = Collector(phase="plan", known_features={"cart"})
    add = tools(c)["add_test_case"].handler
    case = {"feature_id": "cart", "title": "t", "kind": "boundary", "priority": "P1", "steps": ["s"], "expected": "e"}
    await add(case)
    await add(case)
    assert [x.id for x in c.test_cases] == ["TC-cart-01", "TC-cart-02"]
    assert (await add({**case, "feature_id": "nope"})).get("is_error")
    assert (await add({**case, "priority": "P0"})).get("is_error")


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
