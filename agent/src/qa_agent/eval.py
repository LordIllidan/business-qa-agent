"""Score a finished run against a ground-truth list of known defects (no LLM).

The demo shop plants defects (demo/defects.yaml); this measures how well a run found them, so
prompt and skill changes can be compared with numbers instead of impressions:

    recall     = planted defects found by a confirmed report / planted defects active in the run
    precision  = confirmed reports matching a planted defect / confirmed reports
    guarded    = found defects that also have a red regression test (the suite catches them again)
    rejected   = planted defects the agent reported but the verifier rejected (verifier misses)

A report matches a planted defect when one of its `match` regexes (case-insensitive) finds the
report's title + expected + actual + steps text.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from .graph import split_test_id


class KnownDefect(BaseModel):
    id: str
    title: str
    requirement: str = ""
    feature_hint: str = ""
    default: bool = False
    match: list[str] = Field(min_length=1)

    def matches(self, text: str) -> bool:
        return any(re.search(pattern, text, re.IGNORECASE | re.DOTALL) for pattern in self.match)


def load_truth(path: Path) -> list[KnownDefect]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [KnownDefect.model_validate(d) for d in data.get("defects", [])]


def defect_text(defect: dict[str, Any]) -> str:
    verdict = defect.get("verdict") or {}
    parts = [defect.get("title", ""), defect.get("expected", ""), defect.get("actual", "")]
    parts += defect.get("steps", []) + verdict.get("reproduction", []) + [verdict.get("summary", "")]
    return "\n".join(parts)


def evaluate(results: dict[str, Any], truth: list[KnownDefect], active: set[str] | None = None) -> dict[str, Any]:
    active_ids = active if active is not None else {d.id for d in truth if d.default}
    unknown = active_ids - {d.id for d in truth}
    if unknown:
        raise ValueError(f"unknown defect ids: {sorted(unknown)}")
    planted = [d for d in truth if d.id in active_ids]
    reports = results.get("defects", [])
    confirmed = [d for d in reports if d["verdict"]["status"] == "confirmed"]
    rejected = [d for d in reports if d["verdict"]["status"] in ("not_reproducible", "works_as_designed")]
    tests = {split_test_id(t["id"]): t for t in (results.get("stability") or {}).get("tests", [])}

    def red_test(defect: dict[str, Any]) -> bool:
        if defect.get("test"):
            test = tests.get(split_test_id(defect["test"]))
            if test and test["status"] in ("failing", "flaky"):
                return True
        case = defect.get("case_id")
        return bool(case) and any(case in t.get("cases", []) and t["status"] != "passing" for t in tests.values())

    rows = []
    for known in planted:
        hits = [d for d in confirmed if known.matches(defect_text(d))]
        rows.append(
            {
                "id": known.id,
                "title": known.title,
                "requirement": known.requirement,
                "found": bool(hits),
                "reports": [d["id"] for d in hits],
                "guarded": any(red_test(d) for d in hits),
                "rejected_reports": [d["id"] for d in rejected if known.matches(defect_text(d))],
            }
        )
    false_positives = []
    for report in confirmed:
        matched = [k.id for k in planted if k.matches(defect_text(report))]
        if not matched:
            inactive = [k.id for k in truth if k.id not in active_ids and k.matches(defect_text(report))]
            false_positives.append({"id": report["id"], "title": report["title"], "matches_inactive": inactive})
    found = sum(r["found"] for r in rows)
    true_reports = len(confirmed) - len(false_positives)
    return {
        "run_id": results.get("run_id"),
        "active": sorted(active_ids),
        "recall": round(found / len(planted), 3) if planted else None,
        "precision": round(true_reports / len(confirmed), 3) if confirmed else None,
        "guarded": sum(r["guarded"] for r in rows),
        "found": found,
        "planted": len(planted),
        "confirmed_reports": len(confirmed),
        "defects": rows,
        "false_positives": false_positives,
        "verifier_misses": [r["id"] for r in rows if not r["found"] and r["rejected_reports"]],
        "cost_usd": round(sum(s.get("cost_usd", 0) for s in results.get("sessions", [])), 2),
    }


def eval_md(score: dict[str, Any]) -> str:
    def pct(value: float | None) -> str:
        return "-" if value is None else f"{value:.0%}"

    lines = [
        f"# Evaluation: `{score['run_id']}`",
        "",
        f"Planted defects active: {', '.join(score['active']) or '-'}",
        "",
        "| metric | value |",
        "|---|---|",
        f"| recall | {pct(score['recall'])} ({score['found']}/{score['planted']}) |",
        f"| precision | {pct(score['precision'])} ({score['confirmed_reports']} confirmed reports, "
        f"{len(score['false_positives'])} not matching a planted defect) |",
        f"| guarded by a red regression test | {score['guarded']}/{score['found']} |",
        f"| cost | ${score['cost_usd']:.2f} |",
        "",
        "| defect | found | reports | red test | rejected by verifier |",
        "|---|---|---|---|---|",
    ]
    for row in score["defects"]:
        found = "yes" if row["found"] else "**no**"
        reports = ", ".join(row["reports"]) or "-"
        rejected = ", ".join(row["rejected_reports"]) or "-"
        guarded = "yes" if row["guarded"] else "-"
        lines.append(f"| {row['id']} {row['title']} | {found} | {reports} | {guarded} | {rejected} |")
    if score["false_positives"]:
        lines += ["", "Confirmed reports matching no planted defect (real extra defect, duplicate or false positive):"]
        for fp in score["false_positives"]:
            extra = f" (matches inactive {', '.join(fp['matches_inactive'])})" if fp["matches_inactive"] else ""
            lines.append(f"- {fp['id']}: {fp['title']}{extra}")
    return "\n".join(lines) + "\n"


def run_eval(run_dir: Path, truth_path: Path, active: set[str] | None) -> dict[str, Any]:
    results_path = run_dir / "results.json"
    if not results_path.exists():
        raise FileNotFoundError(f"{results_path} not found: finish the run (or `report` it) first")
    score = evaluate(json.loads(results_path.read_text(encoding="utf-8")), load_truth(truth_path), active)
    (run_dir / "eval.json").write_bytes(json.dumps(score, indent=2, ensure_ascii=False).encode())
    (run_dir / "eval.md").write_bytes(eval_md(score).encode())
    return score
