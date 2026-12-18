"""Deterministic report rendering (no LLM): app map, test scope, test cases, defects, summary.

Files in runs/<run_id>/:
    report.md         summary: what was tested, defects, requirements, suite stability and quality, gaps, cost
    app-map.md        features, journeys, roles, business rules, requirements (discovery + exploration)
    test-scope.md     the test scope: traceability matrix, open questions, cases to review, test cases
    test-cases.json   test cases (machine-readable) / test-cases.csv (import into a test tool)
    defects.md        verified defects with reproduction steps and evidence
    results.json      everything above as data (also the input of `run --baseline` and `eval`)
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
from .trace import (
    STATUS_ORDER,
    active_cases,
    answers_of,
    automated_by,
    cases_to_review,
    features_of,
    merge_defects,
    requirements_of,
    scripts_of,
    traceability,
)

__all__ = ["merge_defects", "write_report"]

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
        "journeys": "Ścieżki end-to-end",
        "spans": "Przebieg",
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
        "requirement": "Wymaganie",
        "matrix": "Macierz funkcja × priorytet",
        "trace": "Śledzenie wymagań",
        "trace_hint": "Wymaganie → przypadki → testy → defekty. Wymaganie bez przypadku i bez wyłączenia to luka.",
        "uncovered": "Wymagania bez przypadków testowych",
        "excluded": "Wymagania wyłączone z zakresu",
        "covered": "pokryte",
        "met": "spełnione",
        "questions": "Pytania do analityka",
        "questions_hint": "Dokumenty milczą albo są niejednoznaczne. "
        "Do czasu odpowiedzi testy przyjmują podane założenie.",
        "question": "Pytanie",
        "assumption": "Założenie",
        "answer": "Odpowiedź operatora",
        "budget": "budżet",
        "variants": "Przeglądarki",
        "budget_skipped": "pominięte sesje (wyczerpany budżet)",
        "impact": "Wpływ",
        "review": "Przypadki do potwierdzenia",
        "review_hint": "Oczekiwany rezultat nie wynika z wymagań (zaobserwowane zachowanie albo wniosek agenta). "
        "Test może utrwalać błąd: potwierdź albo popraw.",
        "oracle": "Źródło oczekiwania",
        "oracle_requirement": "wymaganie",
        "oracle_observed": "zaobserwowane zachowanie",
        "oracle_inferred": "wniosek agenta",
        "st_excluded": "wyłączone",
        "st_uncovered": "brak przypadków",
        "st_manual": "tylko ręczne",
        "st_not_run": "nieuruchomione",
        "st_failing": "niespełnione",
        "st_flaky": "niestabilne",
        "st_passing": "spełnione",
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
        "lint": "Jakość zestawu (kontrola statyczna)",
        "lint_ok": "bez błędów",
        "test": "Test",
        "status": "Status",
        "test_data": "Dane testowe utworzone w aplikacji",
        "notes": "Notatki",
        "maintenance": "Utrzymanie zestawu",
        "baseline": "Przebieg bazowy",
        "baseline_failing": "testy czerwone na starcie",
        "retired": "Wycofane przypadki",
        "change": "Zmiana",
        "file": "Plik",
        "classification": "Klasyfikacja",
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
        "journeys": "End-to-end journeys",
        "spans": "Crosses",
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
        "requirement": "Requirement",
        "matrix": "Feature × priority matrix",
        "trace": "Requirement traceability",
        "trace_hint": "Requirement → cases → tests → defects. A requirement without a case or an exclusion is a gap.",
        "uncovered": "Requirements without test cases",
        "excluded": "Requirements excluded from the scope",
        "covered": "covered",
        "met": "met",
        "questions": "Questions for the analyst",
        "questions_hint": "The documents are silent or ambiguous. Until answered, the tests use the stated assumption.",
        "question": "Question",
        "assumption": "Assumption",
        "answer": "Operator answer",
        "budget": "budget",
        "variants": "Browsers",
        "budget_skipped": "sessions skipped (budget exhausted)",
        "impact": "Impact",
        "review": "Cases to confirm",
        "review_hint": "The expected result does not come from a requirement (observed behaviour or the agent's "
        "inference). The test may be locking in a bug: confirm or correct it.",
        "oracle": "Oracle",
        "oracle_requirement": "requirement",
        "oracle_observed": "observed behaviour",
        "oracle_inferred": "agent's inference",
        "st_excluded": "excluded",
        "st_uncovered": "no cases",
        "st_manual": "manual only",
        "st_not_run": "not run",
        "st_failing": "not met",
        "st_flaky": "flaky",
        "st_passing": "met",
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
        "lint": "Suite quality (static check)",
        "lint_ok": "no errors",
        "test": "Test",
        "status": "Status",
        "test_data": "Test data created in the application",
        "notes": "Notes",
        "maintenance": "Suite maintenance",
        "baseline": "Baseline run",
        "baseline_failing": "tests red at the start",
        "retired": "Retired cases",
        "change": "Change",
        "file": "File",
        "classification": "Classification",
    },
}


def _bullets(items: list[str], none: str) -> list[str]:
    return [f"- {item}" for item in items] if items else [f"- _{none}_"]


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _section(title: str, items: list[str], none: str) -> list[str]:
    return [f"## {title}", "", *_bullets(items, none), ""]


def _oracle(case: dict[str, Any], t: dict[str, str]) -> str:
    oracle = case.get("oracle", "requirement")
    note = f" ({case['oracle_note']})" if case.get("oracle_note") else ""
    return t.get(f"oracle_{oracle}", oracle) + note


def _feature_block(f: dict[str, Any], t: dict[str, str]) -> list[str]:
    change = f" · {t['change']}: {f['change']}" if f.get("change") not in (None, "new") else ""
    lines = [f"## {f['name']} (`{f['id']}`)", "", f["description"], ""]
    if f.get("spans"):
        lines.append(f"- {t['spans']}: {' → '.join(f'`{s}`' for s in f['spans'])}")
    lines += [
        f"- {t['risk']}: {f.get('risk', '-')}{change}",
        f"- {t['roles']}: {', '.join(f.get('roles', [])) or '-'}",
        f"- {t['entry_url']}: {f.get('entry_url') or '-'}",
        f"- {t['requirements']}: {', '.join(f.get('requirement_refs', [])) or '-'}",
        "",
        f"**{t['rules']}**",
        "",
        *_bullets(f.get("business_rules", []), t["none"]),
        "",
    ]
    return lines


def app_map_md(state: dict[str, Any], engagement: Engagement, t: dict[str, str]) -> str:
    lines = [f"# {t['app_map']}: {engagement.name}", "", f"{t['application']}: {engagement.base_url}", ""]
    for f in features_of(state, "feature"):
        lines += _feature_block(f, t)
    journeys = features_of(state, "journey")
    if journeys:
        lines += [f"# {t['journeys']}", ""]
        for f in journeys:
            lines += _feature_block(f, t)
    requirements = requirements_of(state)
    if requirements:
        lines += [f"## {t['requirements']}", "", f"| ID | {t['requirement']} | |", "|---|---|---|"]
        lines += [f"| {r['id']} | {_cell(r['title'])} | {_cell(r['text'])} |" for r in requirements]
        lines.append("")
    notes = state.get("notes", [])
    if notes:
        lines += [f"## {t['notes']}", ""]
        for n in notes:
            lines += [f"### {n['title']} ({n['phase']})", "", n["body"], ""]
    return "\n".join(lines)


def trace_md(state: dict[str, Any], t: dict[str, str]) -> list[str]:
    rows = traceability(state)
    if not rows:
        return []
    lines = [
        f"## {t['trace']}",
        "",
        t["trace_hint"],
        "",
        f"| {t['requirement']} | {t['cases']} | {t['tests']} | {t['defects']} | {t['status']} |",
        "|---|---|---|---|---|",
    ]
    for row in rows:
        r = row["requirement"]
        status = t[f"st_{row['status']}"] + (f": {row['reason']}" if row["reason"] else "")
        lines.append(
            f"| **{r['id']}** {_cell(r['title'])} | {', '.join(row['cases']) or '-'} | {len(row['tests'])} | "
            f"{', '.join(row['defects']) or '-'} | {_cell(status)} |"
        )
    lines.append("")
    uncovered = [
        f"**{row['requirement']['id']}** {row['requirement']['title']}" for row in rows if row["status"] == "uncovered"
    ]
    if uncovered:
        lines += [f"### {t['uncovered']}", "", *_bullets(uncovered, t["none"]), ""]
    return lines


def questions_md(state: dict[str, Any], t: dict[str, str]) -> list[str]:
    questions = state.get("questions", [])
    if not questions:
        return []
    answers = answers_of(state)
    lines = [f"## {t['questions']}", "", t["questions_hint"], ""]
    for i, q in enumerate(questions, 1):
        about = ", ".join(x for x in (q.get("requirement_id"), q.get("feature_id")) if x)
        lines += [f"{i}. **{q['question']}**" + (f" ({about})" if about else "")]
        if q.get("context"):
            lines.append(f"   - {q['context']}")
        if i in answers:
            lines.append(f"   - {t['answer']}: {answers[i]}")
        else:
            lines.append(f"   - {t['assumption']}: {q['assumption']}")
        if q.get("impact"):
            lines.append(f"   - {t['impact']}: {q['impact']}")
    return [*lines, ""]


def test_scope_md(state: dict[str, Any], engagement: Engagement, t: dict[str, str]) -> str:
    scope = state.get("scope_doc")
    cases = active_cases(state)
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
    lines.append("")
    lines += trace_md(state, t)
    exclusions = [f"**{e['requirement_id']}**: {e['reason']}" for e in state.get("requirement_exclusions", [])]
    if exclusions:
        lines += _section(t["excluded"], exclusions, t["none"])
    lines += questions_md(state, t)
    review = cases_to_review(state)
    if review:
        lines += [f"## {t['review']}", "", t["review_hint"], ""]
        lines += [f"- **{c['id']}** {c['title']}: {_oracle(c, t)}" for c in review]
        lines.append("")
    retired = [f"**{r['case_id']}**: {r['reason']}" for r in state.get("retired_cases", [])]
    if retired:
        lines += _section(t["retired"], retired, t["none"])

    lines += [f"## {t['cases']}", ""]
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
            f"- {t['oracle']}: {_oracle(case, t)}",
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
        case += f" · {d['category']}" if d.get("category", "functional") != "functional" else ""
        lines += [
            f"## {d['id']}: {d['title']}",
            "",
            f"- {t['verdict']}: **{v['status']}** · {t['severity']}: {v['severity']} · "
            f"{t['feature']}: {d['feature_id']}{case}",
            f"- {t['requirements']}: {', '.join(d.get('requirement_refs', [])) or '-'} · "
            f"{t['oracle']}: {_oracle(d, t)}",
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


def _lint_lines(lint: dict[str, Any], t: dict[str, str]) -> list[str]:
    lines = [f"## {t['lint']}", ""]
    if not lint:
        return [*lines, f"- _{t['none']}_", ""]
    if lint.get("error"):
        return [*lines, f"- error: {lint['error']}", ""]
    findings = lint.get("findings", [])
    if not any(f["severity"] == "error" for f in findings):
        lines.append(f"- {t['lint_ok']} ({len(findings)} warning(s))")
    for f in findings:
        where = (
            f"{f['file']}" + (f"::{f['test']}" if f.get("test") else "") + (f":{f['line']}" if f.get("line") else "")
        )
        lines.append(f"- **{f['severity']}** `{f['rule']}` {where}: {f['message']}")
    return [*lines, ""]


def report_md(state: dict[str, Any], defects: list[dict[str, Any]], engagement: Engagement, t: dict[str, str]) -> str:
    cases = active_cases(state)
    automated = automated_by(state)
    stability = state.get("stability") or {}
    tests = stability.get("tests", [])
    counts = {s: sum(x["status"] == s for x in tests) for s in ("passing", "flaky", "failing")}
    sessions = state.get("sessions", [])
    cost = sum(s.get("cost_usd", 0) for s in sessions)
    by_status = {s: [d for d in defects if d["verdict"]["status"] == s] for s in STATUS_ORDER}
    trace = traceability(state)
    lint = state.get("lint") or {}
    rows = [
        f"| {t['features']} | {len(features_of(state, 'feature'))} · {t['journeys']}: "
        f"{len(features_of(state, 'journey'))} |",
        f"| {t['cases']} | {len(cases)} ({sum(c['id'] in automated for c in cases)} {t['automated']}) |",
        f"| {t['tests']} | {len(tests)}: {counts['passing']} {t['passing']}, {counts['flaky']} {t['flaky']}, "
        f"{counts['failing']} {t['failing']} |",
        f"| {t['confirmed']} | {len(by_status['confirmed'])} |",
    ]
    variants = sorted({x.get("variant") for x in tests if x.get("variant")})
    if len(variants) > 1:
        per = [
            f"{v}: {sum(x.get('variant') == v and x['status'] == 'passing' for x in tests)}/"
            f"{sum(x.get('variant') == v for x in tests)}"
            for v in variants
        ]
        rows.append(f"| {t['variants']} | {', '.join(per)} {t['passing']} |")
    if trace:
        covered = sum(r["status"] not in ("uncovered",) for r in trace)
        met = sum(r["status"] == "passing" for r in trace)
        rows.append(f"| {t['requirements']} | {covered}/{len(trace)} {t['covered']}, {met} {t['met']} |")
    if state.get("questions"):
        rows.append(f"| {t['questions']} | {len(state['questions'])} |")
    review = cases_to_review(state)
    if review:
        rows.append(f"| {t['review']} | {len(review)} |")
    if lint and not lint.get("error"):
        rows.append(f"| {t['lint']} | {lint.get('errors', 0)} error(s), {lint.get('warnings', 0)} warning(s) |")
    baseline = state.get("baseline")
    if baseline:
        rows.append(
            f"| {t['baseline']} | `{baseline['run_id']}`: {len(baseline.get('failing', []))} {t['baseline_failing']} |"
        )
    limit = state.get("budget_usd")
    spent = f"${cost:.2f}" + (f" / {t['budget']} ${limit:.2f}" if limit else "")
    rows.append(f"| {t['cost']} | {spent} ({len(sessions)} sessions) |")
    skipped = [s["label"] for s in sessions if s.get("stop_reason") == "budget"]
    if skipped:
        rows.append(f"| {t['budget_skipped']} | {len(skipped)}: {', '.join(skipped)} |")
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
        *rows,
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
    not_met = [f"**{r['requirement']['id']}** {r['requirement']['title']}: {t['st_' + r['status']]}"
               for r in trace if r["status"] in ("failing", "uncovered")]  # fmt: skip
    if not_met:
        lines += _section(t["trace"], not_met, t["none"])
    maintenance = state.get("maintenance", [])
    if maintenance:
        lines += [f"## {t['maintenance']}", "", f"| {t['file']} | {t['test']} | {t['classification']} | |"]
        lines.append("|---|---|---|---|")
        lines += [
            f"| `{m['file']}` | {m.get('test') or '-'} | {m['classification']}"
            + (f" ({m['defect_id']})" if m.get("defect_id") else "")
            + f" | {_cell(m['summary'])} |"
            for m in maintenance
        ]
        lines.append("")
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
    if scripts_of(state):
        lines += _lint_lines(lint, t)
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
            "oracle",
            "oracle_note",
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
                c.get("oracle", ""),
                c.get("oracle_note", ""),
                ", ".join(automated.get(c["id"], [])),
            ]
        )
    return buffer.getvalue()


def write_report(out_dir: Path, state: dict[str, Any], engagement: Engagement) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    t = TEXT[engagement.language]
    defects = merge_defects(state)
    cases = active_cases(state)

    def write(name: str, text: str) -> None:
        (out_dir / name).write_bytes(text.encode("utf-8"))

    write("app-map.md", app_map_md(state, engagement, t))
    write("test-scope.md", test_scope_md(state, engagement, t))
    write("defects.md", defects_md(defects, engagement, t))
    write("report.md", report_md(state, defects, engagement, t))
    write("test-cases.json", json.dumps(cases, indent=2, ensure_ascii=False))
    write("test-cases.csv", cases_csv(cases, automated_by(state)))
    lists = (
        "features",
        "requirements",
        "requirement_exclusions",
        "questions",
        "answers",
        "coverage",
        "test_data",
        "test_cases",
        "retired_cases",
        "maintenance",
        "scripts",
        "notes",
        "sessions",
    )
    results = {
        "run_id": state.get("run_id"),
        "application": engagement.name,
        "generated": datetime.now(UTC).isoformat(),
        **{key: state.get(key, []) for key in lists},
        "scope": state.get("scope_doc"),
        "defects": defects,
        "traceability": traceability(state),
        "stability": state.get("stability"),
        "lint": state.get("lint"),
        "baseline": state.get("baseline"),
        "budget_usd": state.get("budget_usd"),
    }
    write("results.json", json.dumps(results, indent=2, ensure_ascii=False))
