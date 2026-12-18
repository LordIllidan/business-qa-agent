"""Scoring a run against known (planted) defects."""

import json
from pathlib import Path

import pytest

from qa_agent.eval import KnownDefect, evaluate, run_eval

TRUTH = [
    KnownDefect(id="D1", title="Rabat wielokrotnie", default=True, match=[r"(kod|rabat).{0,40}(dwa razy|wielokrotn)"]),
    KnownDefect(id="D2", title="Brak limitu", default=True, match=[r"limit|1[1-9] sztuk"]),
    KnownDefect(id="D4", title="Kod pocztowy", match=[r"pocztow"]),
]


def report(did: str, title: str, status: str = "confirmed", **extra) -> dict:
    return {
        "id": did,
        "title": title,
        "expected": "",
        "actual": "",
        "steps": [],
        "verdict": {"status": status, "summary": "", "reproduction": []},
        **extra,
    }


def test_recall_precision_and_guarded() -> None:
    results = {
        "run_id": "r1",
        "defects": [
            report("D-a", "Kod RABAT10 działa dwa razy", test="test_cart.py::test_once"),
            report("D-b", "Literówka w stopce"),
            report("D-c", "Kod pocztowy 00000 przyjęty"),
            report("D-d", "Brak limitu 10 sztuk", status="not_reproducible"),
        ],
        "stability": {"tests": [{"id": "tests/test_cart.py::test_once[chromium]", "status": "failing", "cases": []}]},
        "sessions": [{"cost_usd": 1.5}, {"cost_usd": 0.25}],
    }
    score = evaluate(results, TRUTH)
    assert score["active"] == ["D1", "D2"]
    assert (score["found"], score["planted"], score["recall"]) == (1, 2, 0.5)
    assert score["precision"] == round(1 / 3, 3)
    assert score["guarded"] == 1
    assert score["verifier_misses"] == ["D2"]
    assert [fp["id"] for fp in score["false_positives"]] == ["D-b", "D-c"]
    assert score["false_positives"][1]["matches_inactive"] == ["D4"]
    assert score["cost_usd"] == 1.75

    variant = evaluate(results, TRUTH, active={"D4"})
    assert (variant["found"], variant["planted"]) == (1, 1)
    with pytest.raises(ValueError):
        evaluate(results, TRUTH, active={"D9"})


def test_run_eval_writes_files(tmp_path: Path) -> None:
    (tmp_path / "r1").mkdir()
    (tmp_path / "r1" / "results.json").write_text(json.dumps({"run_id": "r1", "defects": []}), encoding="utf-8")
    truth = tmp_path / "defects.yaml"
    truth.write_text("defects:\n  - {id: D1, title: t, default: true, match: ['x']}\n", encoding="utf-8")
    score = run_eval(tmp_path / "r1", truth, None)
    assert score["recall"] == 0.0 and score["precision"] is None
    assert "| recall | 0% (0/1) |" in (tmp_path / "r1" / "eval.md").read_text(encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        run_eval(tmp_path / "missing", truth, None)


def test_demo_ground_truth_loads_and_matches_typical_reports() -> None:
    from qa_agent.eval import load_truth

    truth = {d.id: d for d in load_truth(Path(__file__).resolve().parents[2] / "demo" / "defects.yaml")}
    assert [i for i, d in truth.items() if d.default] == ["D1", "D2", "D3"]
    assert truth["D1"].matches("Kod rabatowy RABAT10 można zastosować dwa razy")
    assert truth["D3"].matches("Brak darmowej dostawy kurierem przy wartości dokładnie 200,00 zł")
    assert not truth["D1"].matches("Brak darmowej dostawy kurierem przy wartości dokładnie 200,00 zł")
