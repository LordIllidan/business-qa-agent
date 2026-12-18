"""Deterministic report rendering (no LLM): app map, test scope, test cases, defects, summary.

Files in runs/<run_id>/:
    report.md         summary: what was tested, defects, suite stability, gaps, cost
    app-map.md        features, roles, business rules (discovery + exploration)
    test-scope.md     the test scope document with the test case list and traceability
    test-cases.json   test cases (machine-readable) / test-cases.csv (import into a test tool)
    defects.md        verified defects with reproduction steps and evidence
    results.json      everything above as data, plus coverage, test data and sessions
    suite/            the regression suite (written by the sandbox)
"""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import Engagement

SEVERITY_ORDER = {"blocker": 0, "critical": 1, "major": 2, "minor": 3, "trivial": 4}
STATUS_ORDER = {"confirmed": 0, "unverified": 1, "not_reproducible": 2, "works_as_designed": 3}

TEXT = {
    "pl": {
        "report": "Raport z testów",
        "app_map": "Mapa aplikacji",
        "scope": "Zakres testów",
        "defects": "Defekty",
        "generated": "Wygenerowano",
        "application": "Aplikacja",
        "summary": "Podsumowanie",
        "features": "Funkcje biznesowe",
        "cases": "Przypadki testowe",
        "automated": "zautomatyzowane",
        "tests": "Testy regresyjne",
        "passing": "stabilne",
        "flaky": "niestabilne",
        "failing": "czerwone",
        "confirmed": "Potwierdzone defekty",
        "unverified": "Niezweryfikowane zgłoszenia",
        "rejected": "Odrzucone zgłoszenia",
        "gaps": "Luki w pokryciu",
        "sessions": "Sesje agenta",
        "cost": "Koszt",
        "objective": "Cel",
        "in_scope": "W zakresie",
        "out_of_scope": "Poza zakresem",
        "risks": "Ryzyka",
        "assumptions": "Założenia",
        "entry": "Kryteria wejścia",
        "exit": "Kryteria wyjścia",
        "environment": "Środowisko",
        "roles": "Role",
        "rules": "Reguły biznesowe",
        "risk": "Ryzyko",
        "entry_url": "Adres",
        "requirements": "Wymagania",
        "matrix": "Macierz funkcja × priorytet",
        "feature": "Funkcja",
        "priority": "Priorytet",
        "kind": "Rodzaj",
        "role": "Rola",
        "preconditions": "Warunki wstępne",
        "steps": "Kroki",
        "expected": "Oczekiwany rezultat",
        "actual": "Rzeczywisty rezultat",
        "automation": "Automatyzacja",
        "manual": "ręczny",
        "evidence": "Dowody",
        "verdict": "Werdykt",
        "severity": "Waga",
        "none": "brak",
        "not_set": "Agent nie zapisał zakresu (sesja planowania nie zakończyła się).",
        "documents": "Dokumenty",
        "suite": "Uruchomienie zestawu: `suite/README.md`.",
        "stability": "Stabilność zestawu",
        "test": "Test",
        "status": "Status",
        "test_data": "Dane testowe utworzone w aplikacji",
        "notes": "Notatki",
    },
    "en": {
        "report": "Test report",
        "app_map": "Application map",
        "scope": "Test scope",
        "defects": "Defects",
        "generated": "Generated",
        "application": "Application",
        "summary": "Summary",
        "features": "Business features",
        "cases": "Test cases",
        "automated": "automated",
        "tests": "Regression tests",
        "passing": "stable",
        "flaky": "flaky",
        "failing": "failing",
        "confirmed": "Confirmed defects",
        "unverified": "Unverified reports",
        "rejected": "Rejected reports",
        "gaps": "Coverage gaps",
        "sessions": "Agent sessions",
        "cost": "Cost",
        "objective": "Objective",
        "in_scope": "In scope",
        "out_of_scope": "Out of scope",
        "risks": "Risks",
        "assumptions": "Assumptions",
        "entry": "Entry criteria",
        "exit": "Exit criteria",
        "environment": "Environment",
        "roles": "Roles",
        "rules": "Business rules",
        "risk": "Risk",
        "entry_url": "URL",
        "requirements": "Requirements",
        "matrix": "Feature × priority matrix",
        "feature": "Feature",
        "priority": "Priority",
        "kind": "Kind",
        "role": "Role",
        "preconditions": "Preconditions",
        "steps": "Steps",
        "expected": "Expected result",
        "actual": "Actual result",
        "automation": "Automation",
        "manual": "manual",
        "evidence": "Evidence",
        "verdict": "Verdict",
        "severity": "Severity",
        "none": "none",
        "not_set": "The agent did not record a scope (the planning session did not finish).",
        "documents": "Documents",
        "suite": "How to run the suite: `suite/README.md`.",
        "stability": "Suite stability",
        "test": "Test",
        "status": "Status",
        "test_data": "Test data created in the application",
        "notes": "Notes",
    },
}


def features_of(state: dict[str, Any]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for feature in state.get("features", []):
        merged[feature["id"]] = feature
    return list(merged.values())


def merge_defects(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Join each verified defect with its verdict; confirmed first, then by severity."""
    verdicts = {v["defect_id"]: v for v in state.get("verdicts", [])}
    merged = [{**d, "verdict": verdicts[d["id"]]} for d in state.get("defects", []) if d["id"] in verdicts]
    merged.sort(key=lambda d: (STATUS_ORDER[d["verdict"]["status"]], SEVERITY_ORDER[d["verdict"]["severity"]]))
    return merged


def automated_by(state: dict[str, Any]) -> dict[str, list[str]]:
    """case id -> test files that automate it."""
    files: dict[str, list[str]] = {}
    for script in state.get("scripts", []):
        for case_id in script["case_ids"]:
            files.setdefault(case_id, []).append(script["file"])
    return files


def _bullets(items: list[str], none: str) -> list[str]:
    return [f"- {item}" for item in items] if items else [f"- _{none}_"]


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _section(title: str, items: list[str], none: str) -> list[str]:
    return [f"## {title}", "", *_bullets(items, none), ""]


def app_map_md(state: dict[str, Any], engagement: Engagement, t: dict[str, str]) -> str:
    lines = [f"# {t['app_map']}: {engagement.name}", "", f"{t['application']}: {engagement.base_url}", ""]
    for f in features_of(state):
        lines += [
            f"## {f['name']} (`{f['id']}`)",
            "",
            f["description"],
            "",
            f"- {t['risk']}: {f.get('risk', '-')}",
            f"- {t['roles']}: {', '.join(f.get('roles', [])) or '-'}",
            f"- {t['entry_url']}: {f.get('entry_url') or '-'}",
            f"- {t['requirements']}: {', '.join(f.get('requirement_refs', [])) or '-'}",
            "",
            f"**{t['rules']}**",
            "",
            *_bullets(f.get("business_rules", []), t["none"]),
            "",
        ]
    notes = state.get("notes", [])
    if notes:
        lines += [f"## {t['notes']}", ""]
        for n in notes:
            lines += [f"### {n['title']} ({n['phase']})", "", n["body"], ""]
    return "\n".join(lines)


def test_scope_md(state: dict[str, Any], engagement: Engagement, t: dict[str, str]) -> str:
    scope = state.get("scope_doc")
    cases = state.get("test_cases", [])
    automated = automated_by(state)
    lines = [f"# {t['scope']}: {engagement.name}", "", f"{t['generated']}: {datetime.now(UTC):%Y-%m-%d %H:%M} UTC", ""]
    if scope:
        lines += [f"## {t['objective']}", "", scope["objective"], ""]
        lines += _section(t["in_scope"], scope["in_scope"], t["none"])
        lines += _section(t["out_of_scope"], scope.get("out_of_scope", []), t["none"])
        lines += _section(t["risks"], scope.get("risks", []), t["none"])
        lines += _section(t["assumptions"], scope.get("assumptions", []), t["none"])
        lines += _section(t["entry"], scope.get("entry_criteria", []), t["none"])
        lines += _section(t["exit"], scope.get("exit_criteria", []), t["none"])
        lines += [f"## {t['environment']}", "", scope.get("environment") or engagement.base_url, ""]
    else:
        lines += [f"_{t['not_set']}_", ""]

    names = {f["id"]: f["name"] for f in features_of(state)}
    lines += [f"## {t['matrix']}", "", f"| {t['feature']} | P1 | P2 | P3 | {t['automated']} |", "|---|---|---|---|---|"]
    for feature_id, name in names.items():
        mine = [c for c in cases if c["feature_id"] == feature_id]
        counts = [sum(c["priority"] == p for c in mine) for p in ("P1", "P2", "P3")]
        auto = sum(c["id"] in automated for c in mine)
        lines.append(f"| {_cell(name)} | {counts[0]} | {counts[1]} | {counts[2]} | {auto}/{len(mine)} |")
    lines += ["", f"## {t['cases']}", ""]
    for case in sorted(cases, key=lambda c: (c["feature_id"], c["priority"], c["id"])):
        files = automated.get(case["id"])
        if files:
            automation = ", ".join(f"`suite/tests/{f}`" for f in files)
        else:
            automation = "-" if case.get("automate", True) else t["manual"]
        lines += [
            f"### {case['id']}: {case['title']}",
            "",
            f"- {t['feature']}: {names.get(case['feature_id'], case['feature_id'])}",
            f"- {t['priority']}: {case['priority']} · {t['kind']}: {case['kind']} · "
            f"{t['role']}: {case.get('role') or '-'}",
            f"- {t['requirements']}: {', '.join(case.get('requirement_refs', [])) or '-'}",
            f"- {t['automation']}: {automation}",
            "",
            f"**{t['preconditions']}**",
            "",
            *_bullets(case.get("preconditions", []), t["none"]),
            "",
            f"**{t['steps']}**",
            "",
            *[f"{i}. {step}" for i, step in enumerate(case["steps"], 1)],
            "",
            f"**{t['expected']}**: {case['expected']}",
            "",
        ]
    return "\n".join(lines)


def defects_md(defects: list[dict[str, Any]], engagement: Engagement, t: dict[str, str]) -> str:
    lines = [f"# {t['defects']}: {engagement.name}", ""]
    if not defects:
        return "\n".join([*lines, f"_{t['none']}_", ""])
    for d in defects:
        v = d["verdict"]
        evidence = [f"`{a}`" for a in (v.get("action_ids") or d.get("action_ids", []))]
        evidence += [f"![]({s})" for s in (v.get("screenshots") or d.get("screenshots", []))]
        if d.get("test"):
            evidence.append(f"`suite/tests/{d['test'].removeprefix('tests/')}`")
        steps = v.get("reproduction") or d["steps"]
        case = f" · {d['case_id']}" if d.get("case_id") else ""
        lines += [
            f"## {d['id']}: {d['title']}",
            "",
            f"- {t['verdict']}: **{v['status']}** · {t['severity']}: {v['severity']} · "
            f"{t['feature']}: {d['feature_id']}{case}",
            f"- {t['requirements']}: {', '.join(d.get('requirement_refs', [])) or '-'}",
            "",
            v["summary"],
            "",
            f"**{t['steps']}**",
            "",
            *[f"{i}. {step}" for i, step in enumerate(steps, 1)],
            "",
            f"**{t['expected']}**: {d['expected']}",
            "",
            f"**{t['actual']}**: {d['actual']}",
            "",
            f"**{t['evidence']}**: {', '.join(evidence) or '-'}",
            "",
        ]
    return "\n".join(lines)


def report_md(state: dict[str, Any], defects: list[dict[str, Any]], engagement: Engagement, t: dict[str, str]) -> str:
    cases = state.get("test_cases", [])
    automated = automated_by(state)
    stability = state.get("stability") or {}
    tests = stability.get("tests", [])
    counts = {s: sum(x["status"] == s for x in tests) for s in ("passing", "flaky", "failing")}
    sessions = state.get("sessions", [])
    cost = sum(s.get("cost_usd", 0) for s in sessions)
    by_status = {s: [d for d in defects if d["verdict"]["status"] == s] for s in STATUS_ORDER}
    lines = [
        f"# {t['report']}: {engagement.name}",
        "",
        f"{t['application']}: {engagement.base_url} · run `{state.get('run_id')}` · "
        f"{t['generated']}: {datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
        "",
        f"## {t['summary']}",
        "",
        "| | |",
        "|---|---|",
        f"| {t['features']} | {len(features_of(state))} |",
        f"| {t['cases']} | {len(cases)} ({sum(c['id'] in automated for c in cases)} {t['automated']}) |",
        f"| {t['tests']} | {len(tests)}: {counts['passing']} {t['passing']}, {counts['flaky']} {t['flaky']}, "
        f"{counts['failing']} {t['failing']} |",
        f"| {t['confirmed']} | {len(by_status['confirmed'])} |",
        f"| {t['cost']} | ${cost:.2f} ({len(sessions)} sessions) |",
        "",
        f"{t['documents']}: [app-map.md](app-map.md), [test-scope.md](test-scope.md), [defects.md](defects.md), "
        f"`test-cases.csv`, `suite/`. {t['suite']}",
        "",
    ]
    confirmed = [f"**{d['verdict']['severity']}** {d['id']}: {d['title']}" for d in by_status["confirmed"]]
    lines += _section(t["confirmed"], confirmed, t["none"])
    if by_status["unverified"]:
        lines += _section(t["unverified"], [f"{d['id']}: {d['title']}" for d in by_status["unverified"]], t["none"])
    rejected = by_status["not_reproducible"] + by_status["works_as_designed"]
    if rejected:
        items = [f"{d['id']} ({d['verdict']['status']}): {d['title']}: {d['verdict']['summary']}" for d in rejected]
        lines += _section(t["rejected"], items, t["none"])
    lines += [f"## {t['stability']}", ""]
    if stability.get("error"):
        lines.append(f"- error: {stability['error']}")
    elif tests:
        lines += [f"| {t['test']} | {t['status']} | runs | cases |", "|---|---|---|---|"]
        for x in tests:
            lines.append(
                f"| `{x['id']}` | {t.get(x['status'], x['status'])} | "
                f"{' '.join(x['outcomes'])} | {', '.join(x['cases'])} |"
            )
    else:
        lines.append(f"- _{t['none']}_")
    lines.append("")
    gaps = [
        f"[{c['outcome']}] {c['area']} ({c['phase']}): {c['details']}"
        for c in state.get("coverage", [])
        if c["outcome"] != "tested"
    ]
    lines += _section(t["gaps"], gaps, t["none"])
    data = state.get("test_data", [])
    if data:
        lines += _section(
            t["test_data"], [f"{d['kind']}: `{d['identifier']}` {d.get('note', '')}".rstrip() for d in data], t["none"]
        )
    lines += [f"## {t['sessions']}", "", "| session | turns | cost | error |", "|---|---|---|---|"]
    lines += [f"| {s['label']} | {s['turns']} | ${s['cost_usd']:.2f} | {s['is_error']} |" for s in sessions]
    return "\n".join(lines) + "\n"


def cases_csv(cases: list[dict[str, Any]], automated: dict[str, list[str]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        [
            "id",
            "feature",
            "title",
            "priority",
            "kind",
            "role",
            "preconditions",
            "steps",
            "expected",
            "requirements",
            "automated_by",
        ]
    )
    for c in cases:
        writer.writerow(
            [
                c["id"],
                c["feature_id"],
                c["title"],
                c["priority"],
                c["kind"],
                c.get("role", ""),
                "\n".join(c.get("preconditions", [])),
                "\n".join(f"{i}. {s}" for i, s in enumerate(c["steps"], 1)),
                c["expected"],
                ", ".join(c.get("requirement_refs", [])),
                ", ".join(automated.get(c["id"], [])),
            ]
        )
    return buffer.getvalue()


def write_report(out_dir: Path, state: dict[str, Any], engagement: Engagement) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    t = TEXT[engagement.language]
    defects = merge_defects(state)
    cases = state.get("test_cases", [])

    def write(name: str, text: str) -> None:
        (out_dir / name).write_bytes(text.encode("utf-8"))

    write("app-map.md", app_map_md(state, engagement, t))
    write("test-scope.md", test_scope_md(state, engagement, t))
    write("defects.md", defects_md(defects, engagement, t))
    write("report.md", report_md(state, defects, engagement, t))
    write("test-cases.json", json.dumps(cases, indent=2, ensure_ascii=False))
    write("test-cases.csv", cases_csv(cases, automated_by(state)))
    results = {
        "run_id": state.get("run_id"),
        "application": engagement.name,
        "generated": datetime.now(UTC).isoformat(),
        **{key: state.get(key, []) for key in ("features", "coverage", "test_data", "scripts", "notes", "sessions")},
        "scope": state.get("scope_doc"),
        "defects": defects,
        "stability": state.get("stability"),
    }
    write("results.json", json.dumps(results, indent=2, ensure_ascii=False))
