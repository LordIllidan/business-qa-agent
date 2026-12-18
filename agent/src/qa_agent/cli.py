"""Command line entry point: run / resume / report / regress / eval / export / trend / check."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .budget import Budget
from .config import Engagement, Settings
from .eval import run_eval
from .export import export_run
from .graph import build_graph
from .report import merge_defects, write_report
from .review import ReviewError, apply_review, review_template
from .sandbox_api import HttpSandboxApi
from .session import make_claude_runner
from .trend import write_trend

log = logging.getLogger("qa_agent")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="qa-agent", description="Business QA agent (LangGraph + Claude + Playwright)")
    p.add_argument("--target", default=os.environ.get("TARGET_FILE", "/config/target.yaml"))
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="discover the app, write the test scope, automate tests, report defects")
    run.add_argument("--run-id", help="defaults to <target-name>-<timestamp>")
    run.add_argument("--max-features", type=int, help="explore/automate at most N features (default 8)")
    run.add_argument(
        "--review-scope",
        action="store_true",
        help="stop after the test scope is written so you can review it, then `resume`",
    )
    run.add_argument("--budget", type=float, metavar="USD", help="hard cap on the run's LLM cost (QA_BUDGET_USD)")
    run.add_argument(
        "--baseline",
        metavar="RUN_ID",
        help="incremental run: start from that run's map, test cases and suite; fix or triage tests that "
        "fail now and automate only what is new or changed",
    )

    resume = sub.add_parser("resume", help="continue a paused or interrupted run (applies review.yaml)")
    resume.add_argument("run_id")
    resume.add_argument("--budget", type=float, metavar="USD", help="new cap on the whole run's LLM cost")

    report = sub.add_parser("report", help="re-render the documents from a run's last checkpoint")
    report.add_argument("run_id")

    regress = sub.add_parser("regress", help="re-run a run's regression suite (no LLM)")
    regress.add_argument("run_id")
    regress.add_argument("--repeat", type=int, default=1)

    evaluate = sub.add_parser("eval", help="score a run against known defects (e.g. demo/defects.yaml)")
    evaluate.add_argument("run_id")
    evaluate.add_argument("--truth", required=True, help="YAML with the known defects")
    evaluate.add_argument("--active", help="comma-separated ids active in the run (default: the `default: true` ones)")

    export = sub.add_parser("export", help="write Xray / TestRail / Jira import files of a finished run")
    export.add_argument("run_id")
    export.add_argument("--project", default="QA", help="Jira / Xray project key (default QA)")

    trend = sub.add_parser("trend", help="results of all runs and regress re-runs over time (runs/trend.md)")
    trend.add_argument("--app", help="only this application (target name)")
    trend.add_argument("--last", type=int, default=20, help="rows per application (default 20)")

    sub.add_parser("check", help="verify sandbox connectivity, firewall and credentials")
    return p


BASELINE_LISTS = (
    "requirements",
    "requirement_exclusions",
    "questions",
    "answers",
    "test_cases",
    "retired_cases",
    "scripts",
    "notes",
)


def baseline_input(run_id: str, baseline_dir: Path) -> dict:
    """Initial graph input of an incremental run: the baseline's map, requirements, cases and tests."""
    results_path = baseline_dir / "results.json"
    if not results_path.exists():
        raise FileNotFoundError(f"{results_path} not found: the baseline run must have finished")
    results = json.loads(results_path.read_text(encoding="utf-8"))
    state: dict = {"run_id": run_id, "baseline": {"run_id": baseline_dir.name}}
    state["features"] = [{**f, "change": "unchanged"} for f in results.get("features", [])]
    for key in BASELINE_LISTS:
        state[key] = results.get(key) or []
    return state


async def _execute(args: argparse.Namespace, settings: Settings, engagement: Engagement) -> int:
    run_id = getattr(args, "run_id", None) or f"{engagement.name}-{datetime.now(UTC):%Y%m%d-%H%M%S}"
    run_dir = settings.out_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    sandbox = HttpSandboxApi(settings.sandbox_base, settings.sandbox_token)
    budget = Budget(settings.budget_usd, settings.concurrency)
    runner = make_claude_runner(settings, run_dir / "transcripts")
    graph = build_graph(settings, engagement, runner, sandbox, budget)

    async with AsyncSqliteSaver.from_conn_string(str(run_dir / "checkpoints.sqlite")) as saver:
        pause = ["plan"] if getattr(args, "review_scope", False) else None
        app = graph.compile(checkpointer=saver, interrupt_after=pause)
        config = {
            "configurable": {"thread_id": run_id},
            "max_concurrency": settings.concurrency,
            "recursion_limit": 200,
        }

        if args.command == "report":
            write_report(run_dir, (await app.aget_state(config)).values, engagement)
            print(f"report: {run_dir / 'report.md'}")
            return 0

        baseline = getattr(args, "baseline", None)
        if args.command == "run" and baseline:
            if baseline == run_id:
                print("--baseline must name another run", file=sys.stderr)
                return 1
            initial = baseline_input(run_id, settings.out_dir / baseline)
        else:
            initial = {"run_id": run_id}
        if args.command == "run" and settings.budget_usd:
            initial["budget_usd"] = settings.budget_usd
        if args.command == "resume":
            snapshot = await app.aget_state(config)
            if not snapshot.values:
                print(f"no checkpoint for {run_id}", file=sys.stderr)
                return 1
            if not await _apply_review(app, config, snapshot, run_dir):
                return 1
            if settings.budget_usd:
                await app.aupdate_state(config, {"budget_usd": settings.budget_usd})
            budget.limit = settings.budget_usd or snapshot.values.get("budget_usd")
            budget.sync(snapshot.values.get("sessions", []))
        await sandbox.activate(run_id, baseline if args.command == "run" else None)
        if args.command == "run":
            log.info("run %s: %s%s", run_id, engagement.base_url, f" (baseline {baseline})" if baseline else "")
            await app.ainvoke(initial, config)
        else:
            log.info("resuming %s", run_id)
            await app.ainvoke(None, config)

        snapshot = await app.aget_state(config)
        if snapshot.next:
            write_report(run_dir, snapshot.values, engagement)
            review = run_dir / "review.yaml"
            if not review.exists():
                review.write_bytes(review_template(snapshot.values, run_id).encode("utf-8"))
            print(
                f"paused before {list(snapshot.next)}: review {run_dir / 'test-scope.md'}, answer and edit "
                f"{review}, then: qa-agent resume {run_id}"
            )
            return 0
        confirmed = [d for d in merge_defects(snapshot.values) if d["verdict"]["status"] == "confirmed"]
        print(f"report: {run_dir / 'report.md'} ({len(confirmed)} confirmed defect(s))")
        return 2 if confirmed else 0


async def _apply_review(app: Any, config: dict[str, Any], snapshot: Any, run_dir: Path) -> bool:
    """Apply runs/<id>/review.yaml to a run paused after the plan; False when the file is invalid."""
    review = run_dir / "review.yaml"
    if not review.exists():
        return True
    if not snapshot.next or not set(snapshot.next) <= {"author", "gate"}:
        log.warning("review.yaml ignored: the run is not paused after the test scope (next: %s)", snapshot.next)
        return True
    try:
        update, summary = apply_review(snapshot.values, review.read_text(encoding="utf-8"))
    except ReviewError as exc:
        print(f"{review} has errors, nothing applied:", file=sys.stderr)
        for error in exc.errors:
            print(f"- {error}", file=sys.stderr)
        return False
    if update:
        await app.aupdate_state(config, update, as_node="plan")
    review.replace(run_dir / "review.applied.yaml")
    log.info("review applied: %s", ", ".join(summary) or "no changes")
    return True


async def _regress(args: argparse.Namespace, settings: Settings) -> int:
    if not (settings.out_dir / args.run_id / "suite").is_dir():
        print(f"no suite in {settings.out_dir / args.run_id}", file=sys.stderr)
        return 1
    sandbox = HttpSandboxApi(settings.sandbox_base, settings.sandbox_token)
    await sandbox.activate(args.run_id)
    result = await sandbox.stability(args.repeat)
    out = settings.out_dir / args.run_id / f"regression-{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    out.write_bytes(json.dumps(result, indent=2, ensure_ascii=False).encode())
    for test in result["tests"]:
        print(f"{test['status']:8} {test['id']}")
    failing = [t for t in result["tests"] if t["status"] != "passing"]
    print(f"{len(result['tests'])} test(s), {len(failing)} not passing; details: {out}")
    return 1 if failing else 0


async def _check(settings: Settings) -> int:
    ok = True
    async with httpx.AsyncClient(timeout=5) as client:
        try:
            health = await client.get(f"{settings.sandbox_base}/healthz")
            unauth = await client.post(settings.sandbox_url, json={})
            print(f"sandbox health: {health.status_code}")
            print(f"sandbox rejects unauthenticated calls: {unauth.status_code == 401}")
            ok &= health.status_code == 200 and unauth.status_code == 401
        except httpx.HTTPError as exc:
            print(f"sandbox unreachable: {exc}")
            ok = False
        try:
            await client.get("https://example.com")
            print("egress firewall: OPEN (example.com reachable) - expected blocked")
            ok = False
        except httpx.HTTPError:
            print("egress firewall: example.com blocked")
    has_oauth = bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"))
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
    print(f"auth: {'API key' if has_key else 'subscription token' if has_oauth else 'MISSING'}")
    ok &= has_key or has_oauth
    print(f"documents mounted: {settings.docs_dir or 'no'}; source mounted: {settings.source_dir or 'no'}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("httpx", "httpcore", "mcp", "aiosqlite"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    settings = Settings.from_env(
        max_features=getattr(args, "max_features", None), budget_usd=getattr(args, "budget", None)
    )
    if args.command == "check":
        return asyncio.run(_check(settings))
    if args.command == "eval":
        active = {a.strip() for a in args.active.split(",") if a.strip()} if args.active else None
        score = run_eval(settings.out_dir / args.run_id, Path(args.truth), active)
        print(
            f"recall {score['found']}/{score['planted']}, precision "
            f"{score['confirmed_reports'] - len(score['false_positives'])}/{score['confirmed_reports']}, "
            f"guarded {score['guarded']}/{score['found']}: {settings.out_dir / args.run_id / 'eval.md'}"
        )
        return 0
    if args.command == "export":
        run_dir = settings.out_dir / args.run_id
        results_path = run_dir / "results.json"
        if not results_path.exists():
            print(f"{results_path} not found: finish the run (or `report` it) first", file=sys.stderr)
            return 1
        out = export_run(run_dir, json.loads(results_path.read_text(encoding="utf-8")), args.project)
        print(f"export: {out} (see README.md there for the upload commands)")
        return 0
    if args.command == "trend":
        apps = write_trend(settings.out_dir, args.last, args.app)
        print(f"trend: {settings.out_dir / 'trend.md'} ({sum(len(v) for v in apps.values())} entries)")
        return 0
    if not settings.sandbox_token:
        print("SANDBOX_TOKEN is not set", file=sys.stderr)
        return 1
    if args.command == "regress":
        return asyncio.run(_regress(args, settings))
    return asyncio.run(_execute(args, settings, Engagement.load(Path(args.target))))


if __name__ == "__main__":
    raise SystemExit(main())
