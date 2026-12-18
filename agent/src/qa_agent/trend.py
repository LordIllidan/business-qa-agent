"""Results over time: every agent run (results.json) and every `regress` re-run (regression-*.json)
of an application in one table, plus which tests changed status between consecutive entries."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

STATUSES = ("passing", "flaky", "failing")


def _counts(tests: list[dict[str, Any]]) -> dict[str, int]:
    return {s: sum(t["status"] == s for t in tests) for s in STATUSES}


def _entry(kind: str, run_id: str, when: datetime, tests: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {
        "kind": kind,
        "run_id": run_id,
        "time": when.isoformat(),
        "tests": len(tests),
        **_counts(tests),
        "statuses": {t["id"]: t["status"] for t in tests},
        **extra,
    }


def collect(out_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """application -> entries, oldest first."""
    apps: dict[str, list[dict[str, Any]]] = {}
    for results_path in sorted(out_dir.glob("*/results.json")):
        run_dir = results_path.parent
        try:
            results = json.loads(results_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        app = results.get("application") or "?"
        run_id = results.get("run_id") or run_dir.name
        trace = results.get("traceability") or []
        defects = results.get("defects") or []
        when = (
            datetime.fromisoformat(results["generated"])
            if results.get("generated")
            else datetime.fromtimestamp(results_path.stat().st_mtime, UTC)
        )
        apps.setdefault(app, []).append(
            _entry(
                "run",
                run_id,
                when,
                (results.get("stability") or {}).get("tests", []),
                cases=len(results.get("test_cases") or []),
                requirements=len(trace),
                requirements_met=sum(r["status"] == "passing" for r in trace),
                confirmed=sum(d["verdict"]["status"] == "confirmed" for d in defects),
                cost_usd=round(sum(s.get("cost_usd", 0) for s in results.get("sessions") or []), 2),
            )
        )
        for regression in sorted(run_dir.glob("regression-*.json")):
            try:
                data = json.loads(regression.read_text(encoding="utf-8"))
                when = datetime.strptime(regression.stem.removeprefix("regression-"), "%Y%m%dT%H%M%S").replace(
                    tzinfo=UTC
                )
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            apps[app].append(_entry("regress", run_id, when, data.get("tests", [])))
    for entries in apps.values():
        entries.sort(key=lambda e: e["time"])
    return apps


def changes(before: dict[str, str], after: dict[str, str]) -> dict[str, list[str]]:
    return {
        "newly_failing": sorted(t for t, s in after.items() if s != "passing" and before.get(t) == "passing"),
        "fixed": sorted(t for t, s in after.items() if s == "passing" and before.get(t) not in (None, "passing")),
        "added": sorted(set(after) - set(before)),
        "removed": sorted(set(before) - set(after)),
    }


def trend_md(apps: dict[str, list[dict[str, Any]]], last: int) -> str:
    lines = ["# Trend", ""]
    if not apps:
        return "# Trend\n\nNo finished runs yet.\n"
    for app, entries in sorted(apps.items()):
        shown = entries[-last:]
        lines += [
            f"## {app}",
            "",
            "| time (UTC) | kind | run | tests | passing | flaky | failing | Δ | requirements met | confirmed | cost |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        offset = len(entries) - len(shown)
        for i, e in enumerate(shown):
            index = offset + i
            delta = "-"
            if index > 0:
                diff = changes(entries[index - 1]["statuses"], e["statuses"])
                parts = [
                    f"+{len(diff['newly_failing'])} red" if diff["newly_failing"] else "",
                    f"{len(diff['fixed'])} fixed" if diff["fixed"] else "",
                ]
                delta = ", ".join(p for p in parts if p) or "="
            met = f"{e['requirements_met']}/{e['requirements']}" if e.get("requirements") else "-"
            confirmed = e.get("confirmed", "-")
            cost = f"${e['cost_usd']:.2f}" if "cost_usd" in e else "-"
            lines.append(
                f"| {e['time'][:16].replace('T', ' ')} | {e['kind']} | `{e['run_id']}` | {e['tests']} | {e['passing']} "
                f"| {e['flaky']} | {e['failing']} | {delta} | {met} | {confirmed} | {cost} |"
            )
        if len(entries) > 1:
            diff = changes(entries[-2]["statuses"], entries[-1]["statuses"])
            lines += ["", "Since the previous entry:"]
            for key, title in (
                ("newly_failing", "newly failing"),
                ("fixed", "fixed"),
                ("added", "new tests"),
                ("removed", "tests gone"),
            ):
                if diff[key]:
                    lines.append(f"- {title}: " + ", ".join(f"`{t}`" for t in diff[key]))
            if not any(diff.values()):
                lines.append("- no status changes")
        lines.append("")
    return "\n".join(lines)


def write_trend(out_dir: Path, last: int = 20, app: str | None = None) -> dict[str, list[dict[str, Any]]]:
    apps = collect(out_dir)
    if app:
        apps = {k: v for k, v in apps.items() if k == app}
    (out_dir / "trend.md").write_bytes(trend_md(apps, last).encode("utf-8"))
    (out_dir / "trend.json").write_bytes(json.dumps(apps, indent=2, ensure_ascii=False).encode("utf-8"))
    return apps
