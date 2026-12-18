"""Deterministic views over the run state shared by the graph and the reports: latest records,
active test cases, requirement traceability (requirement -> cases -> tests -> defects)."""

from __future__ import annotations

from typing import Any

RISK_ORDER = {"high": 0, "medium": 1, "low": 2}
SEVERITY_ORDER = {"blocker": 0, "critical": 1, "major": 2, "minor": 3, "trivial": 4}
STATUS_ORDER = {"confirmed": 0, "unverified": 1, "not_reproducible": 2, "works_as_designed": 3}


def latest(records: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """Last record per key, in first-seen order (a later session refines an earlier record)."""
    merged: dict[str, dict[str, Any]] = {}
    for record in records:
        merged[record[key]] = record
    return list(merged.values())


def features_of(state: dict[str, Any], kind: str | None = None) -> list[dict[str, Any]]:
    """Latest record per feature id, highest risk first; removed features are left out."""
    features = [f for f in latest(state.get("features", []), "id") if f.get("change") != "removed"]
    if kind:
        features = [f for f in features if f.get("kind", "feature") == kind]
    return sorted(features, key=lambda f: RISK_ORDER.get(f.get("risk", "medium"), 1))


def requirements_of(state: dict[str, Any]) -> list[dict[str, Any]]:
    return latest(state.get("requirements", []), "id")


def active_cases(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Test cases that are not retired and whose feature still exists."""
    retired = {r["case_id"] for r in state.get("retired_cases", [])}
    removed = {f["id"] for f in latest(state.get("features", []), "id") if f.get("change") == "removed"}
    return [
        c
        for c in latest(state.get("test_cases", []), "id")
        if c["id"] not in retired and c["feature_id"] not in removed
    ]


def scripts_of(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Latest registration per test file."""
    return latest(state.get("scripts", []), "file")


def automated_by(state: dict[str, Any]) -> dict[str, list[str]]:
    """case id -> test files that automate it (union of every registration: a maintenance session
    that re-submits a file with only the cases it touched must not orphan the others)."""
    files: dict[str, list[str]] = {}
    for script in state.get("scripts", []):
        for case_id in script["case_ids"]:
            if script["file"] not in files.setdefault(case_id, []):
                files[case_id].append(script["file"])
    return files


def merge_defects(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Join each verified defect with its verdict; confirmed first, then by severity."""
    verdicts = {v["defect_id"]: v for v in state.get("verdicts", [])}
    merged = [{**d, "verdict": verdicts[d["id"]]} for d in state.get("defects", []) if d["id"] in verdicts]
    merged.sort(key=lambda d: (STATUS_ORDER[d["verdict"]["status"]], SEVERITY_ORDER[d["verdict"]["severity"]]))
    return merged


def uncovered_requirements(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Requirements with neither an active test case nor an exclusion."""
    excluded = {e["requirement_id"] for e in state.get("requirement_exclusions", [])}
    covered = {ref for c in active_cases(state) for ref in c.get("requirement_refs", [])}
    return [r for r in requirements_of(state) if r["id"] not in covered and r["id"] not in excluded]


def traceability(state: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per requirement: its cases, tests, confirmed defects and a status.

    Status: excluded | uncovered (no case) | manual (cases, none automated) | not_run (automated,
    no suite result) | failing (a red test or a confirmed defect) | flaky | passing.
    """
    excluded = {e["requirement_id"]: e["reason"] for e in state.get("requirement_exclusions", [])}
    cases = active_cases(state)
    automated = automated_by(state)
    tests = (state.get("stability") or {}).get("tests", [])
    confirmed = [d for d in merge_defects(state) if d["verdict"]["status"] == "confirmed"]
    rows = []
    for requirement in requirements_of(state):
        rid = requirement["id"]
        mine = [c for c in cases if rid in c.get("requirement_refs", [])]
        ids = {c["id"] for c in mine}
        my_tests = [t for t in tests if ids & set(t.get("cases", []))]
        defects = [d for d in confirmed if rid in d.get("requirement_refs", []) or d.get("case_id") in ids]
        if rid in excluded:
            status = "excluded"
        elif not mine:
            status = "uncovered"
        elif not any(c["id"] in automated for c in mine):
            status = "manual"
        elif defects or any(t["status"] == "failing" for t in my_tests):
            status = "failing"
        elif not my_tests:
            status = "not_run"
        elif any(t["status"] == "flaky" for t in my_tests):
            status = "flaky"
        else:
            status = "passing"
        rows.append(
            {
                "requirement": requirement,
                "cases": sorted(ids),
                "tests": [t["id"] for t in my_tests],
                "defects": [d["id"] for d in defects],
                "status": status,
                "reason": excluded.get(rid, ""),
            }
        )
    return rows


def cases_to_review(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Cases whose expected result is not backed by a requirement: a human should confirm them."""
    return [c for c in active_cases(state) if c.get("oracle", "requirement") != "requirement" and not c.get("reviewed")]


def answers_of(state: dict[str, Any]) -> dict[int, str]:
    """question number (1-based) -> the latest operator answer."""
    return {a["question"]: a["answer"] for a in state.get("answers", [])}
