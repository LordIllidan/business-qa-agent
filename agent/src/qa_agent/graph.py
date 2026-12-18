"""LangGraph pipeline: deterministic phases, autonomous Claude sessions inside them.

    START -> prepare -> [maintain x failing baseline file] -> discover -> [explore x feature]
          -> journeys -> plan -> [author x feature/journey] -> gate -> [fix x file with lint errors]
          -> collect -> [verify x defect] -> stabilize -> report -> END

LangGraph owns ordering, fan-out, state and checkpoints (pause after the scope for a human
review, resume after a crash). Every LLM call happens inside a Claude Agent SDK session
(session.py); `prepare`, `gate`, `stabilize` and `report` are deterministic.

Incremental runs (`run --baseline <run>`) start from the baseline's state and suite: `prepare`
runs the old suite and diffs the requirement documents, `maintain` triages each failing test
file (UI change vs regression vs requirement change), and the later phases only touch features
that are new or changed and cases that have no test yet.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import shutil
from pathlib import Path
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from . import prompts
from .budget import SKIPPED, Budget
from .config import Engagement, Settings
from .records import RECORD_LISTS, Collector
from .report import write_report
from .sandbox_api import SandboxApi
from .session import SessionRunner, SessionSpec
from .state import AuthorInput, ExploreInput, FixInput, MaintainInput, RunState, SessionLog, VerifyInput
from .trace import (
    active_cases,
    answers_of,
    automated_by,
    features_of,
    requirements_of,
    scripts_of,
    uncovered_requirements,
)

log = logging.getLogger("qa_agent")

CONTEXT_LIMIT = 15_000
REQUIREMENTS_LIMIT = 12_000
DIFF_LIMIT = 8_000
MAX_CASES_PER_FEATURE = 8
DOC_SUFFIXES = {".md", ".txt", ".rst", ".adoc", ".yaml", ".yml", ".json", ".csv", ".feature", ".html"}
DOC_MAX_BYTES = 1_000_000

__all__ = ["build_graph", "context_text", "dedupe_defects", "docs_diff", "features_of", "split_test_id"]


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "\n... [truncated]"


def context_text(state: RunState, limit: int = CONTEXT_LIMIT) -> str:
    """Compact digest of earlier phases for the next prompt."""
    parts = []
    for kind, title in (("feature", "Features"), ("journey", "Journeys")):
        items = features_of(state, kind)
        if not items:
            continue
        parts.append(f"### {title}")
        for f in items:
            rules = "".join(f"\n  - {r}" for r in f.get("business_rules", []))
            spans = f", spans {' -> '.join(f['spans'])}" if f.get("spans") else ""
            change = f" [{f['change']}]" if f.get("change") not in (None, "new") else ""
            parts.append(
                f"- [{f['id']}]{change} {f['name']} (risk {f.get('risk')}, roles {f.get('roles')}{spans}, "
                f"requirements {f.get('requirement_refs', [])}): {f['description']}{rules}"
            )
    parts += [f"### {n['title']} ({n['phase']})\n{n['body']}" for n in state.get("notes", [])]
    questions = state.get("questions", [])
    answers = answers_of(state)
    if questions:
        parts.append("### Questions (an operator answer overrides the assumption; tests follow the answer)")
        parts += [
            f"- Q{i} {q['question']} -> "
            + (f"OPERATOR ANSWER: {answers[i]}" if i in answers else f"assumption: {q['assumption']}")
            for i, q in enumerate(questions, 1)
        ]
    defects = state.get("defects", [])
    if defects:
        parts.append("### Defects already reported")
        parts += [f"- [{d['id']}] {d['feature_id']}: {d['title']}" for d in defects]
    return _clip("\n\n".join(parts) or "(nothing recorded yet)", limit)


def requirements_text(requirements: list[dict[str, Any]], limit: int = REQUIREMENTS_LIMIT) -> str:
    if not requirements:
        return "(no requirement documents: cases rely on observed behaviour and inference)"
    return _clip("\n".join(f"- [{r['id']}] {r['title']}: {r['text']}" for r in requirements), limit)


def dedupe_defects(defects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    unique = []
    for d in defects:
        key = (d["feature_id"], re.sub(r"\W+", " ", d["title"]).strip().lower())
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def split_test_id(test_id: str) -> tuple[str, str]:
    """ "tests/test_cart.py::test_once[chromium]" -> ("test_cart.py", "test_once")."""
    file, _, name = test_id.partition("::")
    return file.removeprefix("tests/"), re.sub(r"\[[^\]]*\]$", "", name)


def snapshot_docs(source: Path, dest: Path) -> None:
    """Copy the text documents of DOCS_DIR into the run, so a later run can diff against them."""
    if dest.exists():
        shutil.rmtree(dest)
    for path in sorted(source.rglob("*")):
        if path.is_file() and path.suffix.lower() in DOC_SUFFIXES and path.stat().st_size <= DOC_MAX_BYTES:
            target = dest / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)


def docs_diff(old: Path, new: Path, limit: int = DIFF_LIMIT) -> str:
    """Unified diff of two document snapshots ("" when equal or when neither exists)."""

    def files(root: Path) -> dict[str, Path]:
        return {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file()} if root.is_dir() else {}

    before, after = files(old), files(new)
    chunks: list[str] = []
    for name in sorted(before.keys() | after.keys()):
        a = before[name].read_text(encoding="utf-8", errors="replace").splitlines() if name in before else []
        b = after[name].read_text(encoding="utf-8", errors="replace").splitlines() if name in after else []
        if a != b:
            chunks += difflib.unified_diff(a, b, f"baseline/{name}", f"current/{name}", lineterm="", n=2)
    return _clip("\n".join(chunks), limit)


def _merge_updates(*updates: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for update in updates:
        for key, value in update.items():
            merged[key] = merged.get(key, []) + value if isinstance(value, list) else value
    return merged


def build_graph(
    settings: Settings,
    engagement: Engagement,
    runner: SessionRunner,
    sandbox: SandboxApi,
    budget: Budget | None = None,
) -> StateGraph:
    budget = budget or Budget(settings.budget_usd, settings.concurrency)
    docs = str(settings.docs_dir) if settings.docs_dir else None
    source = str(settings.source_dir) if settings.source_dir else None
    system = prompts.system_prompt(engagement.to_prompt(), engagement.language_name, docs, source)
    if settings.concurrency > engagement.max_parallel_lanes():
        log.warning(
            "QA_CONCURRENCY=%d but a role has only %d account(s): parallel sessions will share accounts and "
            "their data (carts, drafts) may collide. Add accounts to the pool in target.yaml.",
            settings.concurrency,
            engagement.max_parallel_lanes(),
        )

    async def run_session(phase: str, label: str, prompt: str, collector: Collector) -> dict[str, Any]:
        grant = budget.acquire()
        if grant is None:
            log.warning("[%s] skipped: run budget $%.2f exhausted", label, budget.limit or 0)
            skipped = SessionLog(
                phase=phase, label=label, is_error=True, stop_reason=SKIPPED, result="budget exhausted"
            )
            return {**collector.as_update(), "sessions": [skipped.model_dump()]}
        token, share = grant
        spec = SessionSpec(
            phase=phase,
            label=label,
            system_prompt=system,
            prompt=prompt,
            max_turns=settings.max_turns.get(phase, 60),
            budget_usd=share,
        )
        try:
            session_log = await runner(spec, collector)
        except Exception as exc:  # keep partial results; the run continues
            log.exception("[%s] session failed", label)
            session_log = SessionLog(phase=phase, label=label, is_error=True, result=f"{type(exc).__name__}: {exc}")
        budget.release(token, session_log.cost_usd)
        update = collector.as_update()
        update["sessions"] = [session_log.model_dump()]
        return update

    async def reset(where: str) -> None:
        if not engagement.reset:
            return
        try:
            log.info("[%s] environment reset: %s", where, await sandbox.reset())
        except Exception as exc:  # a failed reset must not stop the run; the suite result shows the effect
            log.warning("[%s] environment reset failed: %s", where, exc)

    def cases_by_id(state: RunState) -> dict[str, dict[str, Any]]:
        return {c["id"]: c for c in active_cases(state)}

    def feature_of_file(state: RunState, file: str) -> dict[str, Any]:
        features = {f["id"]: f for f in features_of(state)}
        script = next((s for s in scripts_of(state) if s["file"] == file), None)
        if script and script["feature_id"] in features:
            return features[script["feature_id"]]
        return {"id": Path(file).stem.removeprefix("test_").replace("_", "-"), "name": file, "description": ""}

    # --- prepare / maintain ----------------------------------------------------------------
    async def prepare(state: RunState) -> dict[str, Any]:
        run_dir = Path(settings.out_dir) / state["run_id"]
        await reset("prepare")
        if settings.docs_dir:
            snapshot_docs(settings.docs_dir, run_dir / "docs-snapshot")
        baseline = state.get("baseline")
        if not baseline:
            return {}
        old_docs = Path(settings.out_dir) / baseline["run_id"] / "docs-snapshot"
        info = {**baseline, "docs_diff": docs_diff(old_docs, run_dir / "docs-snapshot")}
        try:
            result = await sandbox.stability(1)
            info["failing"] = [t for t in result.get("tests", []) if t["status"] != "passing"]
            info["tests"] = len(result.get("tests", []))
        except Exception as exc:
            log.exception("[prepare] baseline suite run failed")
            info["failing"], info["error"] = [], f"{type(exc).__name__}: {exc}"
        log.info("[prepare] baseline %s: %d failing test(s)", baseline["run_id"], len(info["failing"]))
        return {"baseline": info}

    def route_maintain(state: RunState) -> list[Send] | str:
        failing = (state.get("baseline") or {}).get("failing", [])
        if not failing:
            return "discover"
        by_file: dict[str, list[dict[str, Any]]] = {}
        for test in failing:
            by_file.setdefault(split_test_id(test["id"])[0], []).append(test)
        cases = cases_by_id(state)
        context = context_text(state)
        sends = []
        for lane, (file, tests) in enumerate(sorted(by_file.items())):
            script = next((s for s in scripts_of(state) if s["file"] == file), {"case_ids": []})
            ids = {cid for t in tests for cid in t.get("cases", [])} | set(script["case_ids"])
            payload: MaintainInput = {
                "file": file,
                "feature": feature_of_file(state, file),
                "failures": tests,
                "cases": [cases[i] for i in sorted(ids) if i in cases],
                "docs_diff": state["baseline"].get("docs_diff", ""),
                "context": context,
                "lane": lane,
            }
            sends.append(Send("maintain", payload))
        return sends

    async def maintain(inp: MaintainInput) -> dict[str, Any]:
        prompt = prompts.MAINTAIN.format(
            file=inp["file"],
            failures=json.dumps(inp["failures"], indent=2, ensure_ascii=False),
            cases=json.dumps(inp["cases"], indent=2, ensure_ascii=False),
            docs_diff=inp["docs_diff"] or "(none)",
            context=inp["context"],
            lane=engagement.lane_prompt(inp["lane"]),
        )
        collector = Collector(phase="maintain", allowed_cases={c["id"] for c in inp["cases"]})
        return await run_session("maintain", f"maintain-{Path(inp['file']).stem}", prompt, collector)

    # --- discover / explore / journeys -------------------------------------------------------
    async def discover(state: RunState) -> dict[str, Any]:
        baseline = state.get("baseline")
        delta = ""
        if baseline:
            delta = prompts.DISCOVER_DELTA.format(
                baseline=baseline["run_id"],
                baseline_map=context_text(state) + "\n\nRequirements:\n" + requirements_text(requirements_of(state)),
                docs_diff=baseline.get("docs_diff") or "(none)",
            )
        prompt = prompts.DISCOVER.format(
            requirements_step=prompts.REQUIREMENTS_STEP if docs else prompts.NO_DOCUMENTS_STEP,
            min_features=min(3, settings.max_features),
            max_features=settings.max_features,
            lane=engagement.lane_prompt(0),
            delta=delta,
        )
        collector = Collector(phase="discover", known_requirements={r["id"] for r in requirements_of(state)})
        return await run_session("discover", "discover", prompt, collector)

    def route_explore(state: RunState) -> list[Send] | str:
        context = context_text(state)
        todo = [f for f in features_of(state, "feature") if f.get("change", "new") in ("new", "changed")]
        sends = [
            Send("explore", {"feature": f, "context": context, "lane": lane})
            for lane, f in enumerate(todo[: settings.max_features])
        ]
        return sends or "journeys"

    async def explore(inp: ExploreInput) -> dict[str, Any]:
        feature = inp["feature"]
        prompt = prompts.EXPLORE.format(
            feature=json.dumps(feature, indent=2, ensure_ascii=False),
            context=inp["context"],
            session=feature["id"],
            lane=engagement.lane_prompt(inp["lane"]),
        )
        return await run_session("explore", f"explore-{feature['id']}", prompt, Collector(phase="explore"))

    async def journeys(state: RunState) -> dict[str, Any]:
        features = features_of(state, "feature")
        changed = any(f.get("change", "new") in ("new", "changed") for f in features)
        if len(features) < 2 or settings.max_journeys < 1 or not (changed or not features_of(state, "journey")):
            return {}
        prompt = prompts.JOURNEYS.format(
            context=context_text(state), max_journeys=settings.max_journeys, lane=engagement.lane_prompt(0)
        )
        collector = Collector(phase="journeys", known_features={f["id"] for f in features})
        return await run_session("journeys", "journeys", prompt, collector)

    # --- plan --------------------------------------------------------------------------------
    async def plan(state: RunState) -> dict[str, Any]:
        ids = [f["id"] for f in features_of(state)]
        requirements = requirements_of(state)
        requirement_ids = {r["id"] for r in requirements}
        existing = active_cases(state)
        existing_ids = {c["id"] for c in state.get("test_cases", [])}
        existing_text = ""
        if existing:
            listing = "\n".join(
                f"- {c['id']} [{c['feature_id']}] {c['title']} (refs {c.get('requirement_refs', [])})" for c in existing
            )
            existing_text = prompts.PLAN_EXISTING.format(cases=listing)
        prompt = prompts.PLAN.format(
            context=context_text(state),
            requirement_count=len(requirements),
            requirements=requirements_text(requirements),
            existing=existing_text,
            max_cases=MAX_CASES_PER_FEATURE,
            feature_ids=", ".join(ids),
        )
        collector = Collector(
            phase="plan", known_features=set(ids), known_requirements=requirement_ids, existing_cases=existing_ids
        )
        first = await run_session("plan", "plan", prompt, collector)
        view = {**state, **{k: state.get(k, []) + first.get(k, []) for k in RECORD_LISTS}}
        gaps = uncovered_requirements(view)
        if not gaps:
            return first
        log.info("[plan] %d requirement(s) without a test case, one more planning pass", len(gaps))
        prompt = prompts.PLAN_GAPS.format(
            requirements=requirements_text(gaps), context=context_text(view), feature_ids=", ".join(ids)
        )
        collector = Collector(
            phase="plan",
            known_features=set(ids),
            known_requirements=requirement_ids,
            existing_cases=existing_ids | {c["id"] for c in first.get("test_cases", [])},
        )
        second = await run_session("plan", "plan-gaps", prompt, collector)
        second.pop("scope_doc", None)
        return _merge_updates(first, second)

    # --- author / gate / fix -----------------------------------------------------------------
    def route_author(state: RunState) -> list[Send] | str:
        automated = automated_by(state)
        context = context_text(state)
        sends = []
        for feature in features_of(state):
            cases = [
                c
                for c in active_cases(state)
                if c["feature_id"] == feature["id"] and c.get("automate", True) and c["id"] not in automated
            ]
            if cases:
                payload: AuthorInput = {"feature": feature, "cases": cases, "context": context, "lane": len(sends)}
                sends.append(Send("author", payload))
        return sends or "gate"

    async def author(inp: AuthorInput) -> dict[str, Any]:
        feature = inp["feature"]
        kind = feature.get("kind", "feature")
        prompt = prompts.AUTHOR.format(
            kind=kind,
            kind_title=kind.title(),
            feature=json.dumps(feature, indent=2, ensure_ascii=False),
            cases=json.dumps(inp["cases"], indent=2, ensure_ascii=False),
            context=inp["context"],
            session=feature["id"],
            module=feature["id"].replace("-", "_"),
            lane=engagement.lane_prompt(inp["lane"]),
        )
        collector = Collector(phase="author", allowed_cases={c["id"] for c in inp["cases"]})
        return await run_session("author", f"author-{feature['id']}", prompt, collector)

    async def lint_suite(state: RunState) -> dict[str, Any]:
        """Sandbox lint plus the agent-side check that every case marker names a case of the scope."""
        try:
            result = await sandbox.lint()
        except Exception as exc:
            log.exception("[gate] lint failed")
            return {"error": f"{type(exc).__name__}: {exc}", "tests": [], "findings": [], "errors": 0, "warnings": 0}
        known = {c["id"] for c in active_cases(state)}
        findings = list(result.get("findings", []))
        for test in result.get("tests", []):
            unknown = [cid for cid in test.get("cases", []) if known and cid not in known]
            if unknown:
                findings.append(
                    {
                        "file": test["file"],
                        "test": test["name"],
                        "line": 0,
                        "rule": "unknown-case",
                        "severity": "error",
                        "message": f"case ids not in the test scope: {unknown}",
                    }
                )
        errors = sum(f["severity"] == "error" for f in findings)
        return {**result, "findings": findings, "errors": errors, "warnings": len(findings) - errors}

    async def gate(state: RunState) -> dict[str, Any]:
        if not scripts_of(state):
            return {}
        lint = await lint_suite(state)
        log.info("[gate] lint: %d error(s), %d warning(s)", lint["errors"], lint["warnings"])
        return {"lint": lint}

    def route_fix(state: RunState) -> list[Send] | str:
        errors: dict[str, list[dict[str, Any]]] = {}
        for finding in (state.get("lint") or {}).get("findings", []):
            if finding["severity"] == "error":
                errors.setdefault(finding["file"].removeprefix("tests/"), []).append(finding)
        if not errors:
            return "collect"
        cases = cases_by_id(state)
        sends = []
        for lane, (file, findings) in enumerate(sorted(errors.items())):
            feature = feature_of_file(state, file)
            mine = [c for c in cases.values() if c["feature_id"] == feature["id"]]
            payload: FixInput = {"feature": feature, "file": file, "findings": findings, "cases": mine, "lane": lane}
            sends.append(Send("fix", payload))
        return sends

    async def fix(inp: FixInput) -> dict[str, Any]:
        prompt = prompts.FIX.format(
            file=inp["file"],
            findings=json.dumps(inp["findings"], indent=2, ensure_ascii=False),
            cases=json.dumps(inp["cases"], indent=2, ensure_ascii=False),
            lane=engagement.lane_prompt(inp["lane"]),
        )
        collector = Collector(phase="fix", allowed_cases={c["id"] for c in inp["cases"]})
        return await run_session("fix", f"fix-{Path(inp['file']).stem}", prompt, collector)

    def collect(state: RunState) -> dict[str, Any]:
        return {}

    # --- verify / stabilize / report ---------------------------------------------------------
    def route_verify(state: RunState) -> list[Send] | str:
        done = {v["defect_id"] for v in state.get("verdicts", [])}
        pending = [d for d in dedupe_defects(state.get("defects", [])) if d["id"] not in done]
        if not pending:
            return "stabilize"
        context = context_text({k: state.get(k, []) for k in ("features", "notes", "questions", "answers")})
        log.info("[verify] %d defect(s) to verify", len(pending))
        return [Send("verify", {"defect": d, "context": context, "lane": lane}) for lane, d in enumerate(pending)]

    async def verify(inp: VerifyInput) -> dict[str, Any]:
        defect = inp["defect"]
        prompt = prompts.VERIFY.format(
            defect=json.dumps(defect, indent=2, ensure_ascii=False),
            context=inp["context"],
            session=f"verify-{defect['id']}",
            lane=engagement.lane_prompt(inp["lane"]),
        )
        update = await run_session(
            "verify", f"verify-{defect['id']}", prompt, Collector(phase="verify", defect_under_test=defect["id"])
        )
        if not update["verdicts"]:
            update["verdicts"] = [
                {
                    "defect_id": defect["id"],
                    "status": "unverified",
                    "summary": "The verifier finished without a verdict.",
                    "severity": defect["severity"],
                }
            ]
        return update

    async def stabilize(state: RunState) -> dict[str, Any]:
        if not scripts_of(state):
            log.info("[stabilize] no tests were written, skipping")
            return {}
        await reset("stabilize")
        update: dict[str, Any] = {"lint": await lint_suite(state)}
        log.info("[stabilize] running the suite %d time(s)", settings.repeat)
        try:
            update["stability"] = await sandbox.stability(settings.repeat)
        except Exception as exc:  # the report still renders; the suite can be re-run with `regress`
            log.exception("[stabilize] suite run failed")
            update["stability"] = {"error": f"{type(exc).__name__}: {exc}"}
        return update

    def report(state: RunState) -> dict[str, Any]:
        out = Path(settings.out_dir) / state["run_id"]
        write_report(out, state, engagement)
        log.info("[report] written to %s", out)
        return {"report_dir": str(out)}

    graph = StateGraph(RunState)
    graph.add_node("prepare", prepare)
    graph.add_node("maintain", maintain, input_schema=MaintainInput)
    graph.add_node("discover", discover)
    graph.add_node("explore", explore, input_schema=ExploreInput)
    graph.add_node("journeys", journeys)
    graph.add_node("plan", plan)
    graph.add_node("author", author, input_schema=AuthorInput)
    graph.add_node("gate", gate)
    graph.add_node("fix", fix, input_schema=FixInput)
    graph.add_node("collect", collect)
    graph.add_node("verify", verify, input_schema=VerifyInput)
    graph.add_node("stabilize", stabilize)
    graph.add_node("report", report)
    graph.add_edge(START, "prepare")
    graph.add_conditional_edges("prepare", route_maintain, ["maintain", "discover"])
    graph.add_edge("maintain", "discover")
    graph.add_conditional_edges("discover", route_explore, ["explore", "journeys"])
    graph.add_edge("explore", "journeys")
    graph.add_edge("journeys", "plan")
    graph.add_conditional_edges("plan", route_author, ["author", "gate"])
    graph.add_edge("author", "gate")
    graph.add_conditional_edges("gate", route_fix, ["fix", "collect"])
    graph.add_edge("fix", "collect")
    graph.add_conditional_edges("collect", route_verify, ["verify", "stabilize"])
    graph.add_edge("verify", "stabilize")
    graph.add_edge("stabilize", "report")
    graph.add_edge("report", END)
    return graph
