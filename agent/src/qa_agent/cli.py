"""Command line entry point: run / resume / report / regress / check."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .config import Engagement, Settings
from .graph import build_graph
from .report import merge_defects, write_report
from .sandbox_api import HttpSandboxApi
from .session import make_claude_runner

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

    resume = sub.add_parser("resume", help="continue a paused or interrupted run")
    resume.add_argument("run_id")

    report = sub.add_parser("report", help="re-render the documents from a run's last checkpoint")
    report.add_argument("run_id")

    regress = sub.add_parser("regress", help="re-run a run's regression suite (no LLM)")
    regress.add_argument("run_id")
    regress.add_argument("--repeat", type=int, default=1)

    sub.add_parser("check", help="verify sandbox connectivity, firewall and credentials")
    return p


async def _execute(args: argparse.Namespace, settings: Settings, engagement: Engagement) -> int:
    run_id = getattr(args, "run_id", None) or f"{engagement.name}-{datetime.now(UTC):%Y%m%d-%H%M%S}"
    run_dir = settings.out_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    sandbox = HttpSandboxApi(settings.sandbox_base, settings.sandbox_token)
    graph = build_graph(settings, engagement, make_claude_runner(settings, run_dir / "transcripts"), sandbox)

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

        await sandbox.activate(run_id)
        if args.command == "run":
            log.info("run %s: %s", run_id, engagement.base_url)
            await app.ainvoke({"run_id": run_id}, config)
        else:
            log.info("resuming %s", run_id)
            await app.ainvoke(None, config)

        snapshot = await app.aget_state(config)
        if snapshot.next:
            write_report(run_dir, snapshot.values, engagement)
            print(
                f"paused before {list(snapshot.next)}: review {run_dir / 'test-scope.md'}, "
                f"then: qa-agent resume {run_id}"
            )
            return 0
        confirmed = [d for d in merge_defects(snapshot.values) if d["verdict"]["status"] == "confirmed"]
        print(f"report: {run_dir / 'report.md'} ({len(confirmed)} confirmed defect(s))")
        return 2 if confirmed else 0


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
    settings = Settings.from_env(max_features=getattr(args, "max_features", None))
    if args.command == "check":
        return asyncio.run(_check(settings))
    if not settings.sandbox_token:
        print("SANDBOX_TOKEN is not set", file=sys.stderr)
        return 1
    if args.command == "regress":
        return asyncio.run(_regress(args, settings))
    return asyncio.run(_execute(args, settings, Engagement.load(Path(args.target))))


if __name__ == "__main__":
    raise SystemExit(main())
