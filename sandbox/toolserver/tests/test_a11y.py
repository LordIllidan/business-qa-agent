from pathlib import Path

import pytest

from toolserver.a11y import DEFAULT_TAGS, at_least, axe_path, impact_rank, summarize

TEMPLATE = Path(__file__).resolve().parents[2] / "suite-template"


def violation(rule: str, impact: str | None, nodes: int = 1) -> dict:
    return {
        "id": rule,
        "impact": impact,
        "help": f"{rule} help",
        "helpUrl": f"https://dequeuniversity.com/rules/axe/4.14/{rule}",
        "nodes": [{"target": [f"#el{i}"], "html": f"<button id='el{i}'>  </button>"} for i in range(nodes)],
    }


def test_summary_orders_by_impact_and_caps_nodes() -> None:
    text = summarize(
        [violation("region", "moderate"), violation("button-name", "critical", nodes=5)], "http://shop/checkout"
    )
    lines = text.splitlines()
    assert lines[0] == "axe: 2 violation(s), 6 element(s) on http://shop/checkout"
    assert lines[1].startswith("- button-name [critical] button-name help (5 element(s))")
    assert "https://dequeuniversity.com/rules/axe/4.14/button-name" in lines[2]
    assert "* #el0: <button id='el0'> </button>" in text  # whitespace collapsed
    assert "#el3" not in text and "... 2 more" in text
    assert text.index("button-name") < text.index("region")


def test_summary_handles_empty_nested_targets_and_truncates() -> None:
    assert summarize([], "http://shop/") == "axe: no violations on http://shop/"
    nested = violation("color-contrast", "serious")
    nested["nodes"][0]["target"] = [["iframe#pay", "#card"]]
    nested["nodes"][0]["html"] = "<p>" + "x" * 500 + "</p>"
    text = summarize([nested])
    assert "iframe#pay #card" in text and "<p>" + "x" * 197 + "..." in text and "x" * 300 not in text
    long = summarize([violation(f"rule-{i}", "minor") for i in range(200)], limit=1000)
    assert len(long) < 1200 and long.endswith("use selector= to narrow the check]")


def test_impact_filter() -> None:
    found = [violation("a", "minor"), violation("b", "serious"), violation("c", "critical"), violation("d", None)]
    assert [v["id"] for v in at_least(found, "serious")] == ["b", "c"]
    assert [v["id"] for v in at_least(found, "minor")] == ["a", "b", "c"]
    assert impact_rank(None) == -1 and impact_rank("critical") == 3
    with pytest.raises(ValueError, match="unknown impact"):
        at_least(found, "severe")
    assert DEFAULT_TAGS == ("wcag2a", "wcag2aa", "wcag21a", "wcag21aa")


def test_axe_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("QA_AXE_JS", raising=False)
    assert axe_path(TEMPLATE) == TEMPLATE / "vendor" / "axe.min.js"
    monkeypatch.setenv("QA_AXE_JS", str(tmp_path / "axe.js"))
    assert axe_path(TEMPLATE) == tmp_path / "axe.js"


def test_vendored_axe_is_present_in_the_image() -> None:
    path = TEMPLATE / "vendor" / "axe.min.js"
    if not path.exists():
        pytest.skip("axe.min.js is vendored at image build time (sandbox/Dockerfile)")
    assert path.read_text(encoding="utf-8").startswith("/*! axe v")
