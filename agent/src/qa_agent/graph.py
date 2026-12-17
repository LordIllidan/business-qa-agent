"""LangGraph pipeline: deterministic phases, autonomous Claude sessions inside them.

    START -> discover -> [explore x feature] -> plan -> [author x feature] -> collect
          -> [verify x defect] -> stabilize -> report -> END

LangGraph owns ordering, fan-out, state and checkpoints (pause after the scope for a human
review, resume after a crash). Every LLM call happens inside a Claude Agent SDK session
(session.py); `stabilize` and `report` are deterministic.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from . import prompts
from .config import Engagement, Settings
from .records import Collector
from .report import write_report
from .sandbox_api import SandboxApi
from .session import SessionRunner, SessionSpec
from .state import AuthorInput, ExploreInput, RunState, SessionLog, VerifyInput

log = logging.getLogger("qa_agent")

CONTEXT_LIMIT = 15_000
MAX_CASES_PER_FEATURE = 8
RISK_ORDER = {"high": 0, "medium": 1, "low": 2}


def features_of(state: RunState) -> list[dict[str, Any]]:
    """Latest record per feature id (exploration refines what discovery recorded)."""
    merged: dict[str, dict[str, Any]] = {}
    for feature in state.get("features", []):
        merged[feature["id"]] = feature
    return sorted(merged.values(), key=lambda f: RISK_ORDER.get(f.get("risk", "medium"), 1))


def context_text(state: RunState, limit: int = CONTEXT_LIMIT) -> str:
    """Compact digest of earlier phases for the next prompt."""
    parts = []
    features = features_of(state)
    if features:
        parts.append("### Features")
        for f in features:
            rules = "".join(f"\n  - {r}" for r in f.get("business_rules", []))
            parts.append(
                f"- [{f['id']}] {f['name']} (risk {f.get('risk')}, roles {f.get('roles')}): {f['description']}{rules}"
            )
    parts += [f"### {n['title']} ({n['phase']})\n{n['body']}" for n in state.get("notes", [])]
    defects = state.get("defects", [])
    if defects:
        parts.append("### Defects already reported")
        parts += [f"- [{d['id']}] {d['feature_id']}: {d['title']}" for d in defects]
    text = "\n\n".join(parts) or "(nothing recorded yet)"
    return text if len(text) <= limit else text[:limit] + "\n... [truncated]"


def dedupe_defects(defects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    unique = []
    for d in defects:
        key = (d["feature_id"], re.sub(r"\W+", " ", d["title"]).strip().lower())
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def build_graph(settings: Settings, engagement: Engagement, runner: SessionRunner, sandbox: SandboxApi) -> StateGraph:
    docs = str(settings.docs_dir) if settings.docs_dir else None
    source = str(settings.source_dir) if settings.source_dir else None
    system = prompts.system_prompt(engagement.to_prompt(), engagement.language_name, docs, source)

    async def run_session(phase: str, label: str, prompt: str, collector: Collector) -> dict[str, Any]:
        spec = SessionSpec(
            phase=phase, label=label, system_prompt=system, prompt=prompt, max_turns=settings.max_turns.get(phase, 60)
        )
        try:
            session_log = await runner(spec, collector)
        except Exception as exc:  # keep partial results; the run continues
            log.exception("[%s] session failed", label)
            session_log = SessionLog(phase=phase, label=label, is_error=True, result=f"{type(exc).__name__}: {exc}")
        update = collector.as_update()
        update["sessions"] = [session_log.model_dump()]
        return update

    async def discover(state: RunState) -> dict[str, Any]:
        prompt = prompts.DISCOVER.format(min_features=min(3, settings.max_features), max_features=settings.max_features)
        return await run_session("discover", "discover", prompt, Collector(phase="discover"))

    def route_explore(state: RunState) -> list[Send] | str:
        context = context_text(state)
        sends = [
            Send("explore", {"feature": f, "context": context}) for f in features_of(state)[: settings.max_features]
        ]
        return sends or "plan"

    async def explore(inp: ExploreInput) -> dict[str, Any]:
        feature = inp["feature"]
        prompt = prompts.EXPLORE.format(
            feature=json.dumps(feature, indent=2, ensure_ascii=False), context=inp["context"], session=feature["id"]
        )
        return await run_session("explore", f"explore-{feature['id']}", prompt, Collector(phase="explore"))

    async def plan(state: RunState) -> dict[str, Any]:
        ids = [f["id"] for f in features_of(state)]
        prompt = prompts.PLAN.format(
            context=context_text(state), max_cases=MAX_CASES_PER_FEATURE, feature_ids=", ".join(ids)
        )
        return await run_session("plan", "plan", prompt, Collector(phase="plan", known_features=set(ids)))

    def route_author(state: RunState) -> list[Send] | str:
        features = {f["id"]: f for f in features_of(state)}
        context = context_text(state)
        sends = []
        for feature_id, feature in features.items():
            cases = [
                c for c in state.get("test_cases", []) if c["feature_id"] == feature_id and c.get("automate", True)
            ]
            if cases:
                sends.append(Send("author", {"feature": feature, "cases": cases, "context": context}))
        return sends or "collect"

    async def author(inp: AuthorInput) -> dict[str, Any]:
        feature = inp["feature"]
        prompt = prompts.AUTHOR.format(
            feature=json.dumps(feature, indent=2, ensure_ascii=False),
            cases=json.dumps(inp["cases"], indent=2, ensure_ascii=False),
            context=inp["context"],
            session=feature["id"],
            module=feature["id"].replace("-", "_"),
        )
        collector = Collector(phase="author", allowed_cases={c["id"] for c in inp["cases"]})
        return await run_session("author", f"author-{feature['id']}", prompt, collector)

    def collect(state: RunState) -> dict[str, Any]:
        return {}

    def route_verify(state: RunState) -> list[Send] | str:
        done = {v["defect_id"] for v in state.get("verdicts", [])}
        pending = [d for d in dedupe_defects(state.get("defects", [])) if d["id"] not in done]
        if not pending:
            return "stabilize"
        context = context_text({"features": state.get("features", []), "notes": state.get("notes", [])})
        log.info("[verify] %d defect(s) to verify", len(pending))
        return [Send("verify", {"defect": d, "context": context}) for d in pending]

    async def verify(inp: VerifyInput) -> dict[str, Any]:
        defect = inp["defect"]
        prompt = prompts.VERIFY.format(
            defect=json.dumps(defect, indent=2, ensure_ascii=False),
            context=inp["context"],
            session=f"verify-{defect['id']}",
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
        if not state.get("scripts"):
            log.info("[stabilize] no tests were written, skipping")
            return {}
        log.info("[stabilize] running the suite %d time(s)", settings.repeat)
        try:
            return {"stability": await sandbox.stability(settings.repeat)}
        except Exception as exc:  # the report still renders; the suite can be re-run with `regress`
            log.exception("[stabilize] suite run failed")
            return {"stability": {"error": f"{type(exc).__name__}: {exc}"}}

    def report(state: RunState) -> dict[str, Any]:
        out = Path(settings.out_dir) / state["run_id"]
        write_report(out, state, engagement)
        log.info("[report] written to %s", out)
        return {"report_dir": str(out)}

    graph = StateGraph(RunState)
    graph.add_node("discover", discover)
    graph.add_node("explore", explore, input_schema=ExploreInput)
    graph.add_node("plan", plan)
    graph.add_node("author", author, input_schema=AuthorInput)
    graph.add_node("collect", collect)
    graph.add_node("verify", verify, input_schema=VerifyInput)
    graph.add_node("stabilize", stabilize)
    graph.add_node("report", report)
    graph.add_edge(START, "discover")
    graph.add_conditional_edges("discover", route_explore, ["explore", "plan"])
    graph.add_edge("explore", "plan")
    graph.add_conditional_edges("plan", route_author, ["author", "collect"])
    graph.add_edge("author", "collect")
    graph.add_conditional_edges("collect", route_verify, ["verify", "stabilize"])
    graph.add_edge("verify", "stabilize")
    graph.add_edge("stabilize", "report")
    graph.add_edge("report", END)
    return graph
