"""Per-run workspace and the pytest-playwright regression suite runner.

A run lives in /out/<run_id>/ (bind-mounted to ./runs on the host):
    suite/          the generated regression suite - a standalone pytest-playwright project
    screenshots/    browser_screenshot output
    actions/        one JSONL log per browser session: every click/fill with its locator
    results/        junit XML, traces and screenshots of each suite execution
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import shutil
import signal
import sys
import time
import xml.etree.ElementTree as ET  # noqa: S405 - parses junit XML our own pytest wrote
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .guard import redact, suite_path
from .scope import Scope

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
MAX_OUTPUT = 6_000


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S")


@dataclass(frozen=True)
class Run:
    run_id: str
    root: Path

    @classmethod
    def open(cls, out_dir: Path, run_id: str, template: Path) -> Run:
        if not RUN_ID_RE.match(run_id):
            raise ValueError(f"invalid run id {run_id!r}")
        run = cls(run_id=run_id, root=out_dir / run_id)
        for directory in (run.tests, run.screenshots, run.actions, run.results):
            directory.mkdir(parents=True, exist_ok=True)
        # Seed the suite skeleton without overwriting what an earlier session wrote.
        for source in template.rglob("*"):
            target = run.suite / source.relative_to(template)
            if source.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            elif not target.exists():
                shutil.copyfile(source, target)
        return run

    @property
    def suite(self) -> Path:
        return self.root / "suite"

    @property
    def tests(self) -> Path:
        return self.suite / "tests"

    @property
    def screenshots(self) -> Path:
        return self.root / "screenshots"

    @property
    def actions(self) -> Path:
        return self.root / "actions"

    @property
    def results(self) -> Path:
        return self.root / "results"


def suite_env(scope: Scope, env: dict[str, str] | None = None) -> dict[str, str]:
    """Environment of a suite execution: base URL and QA_<ROLE>_USERNAME / _PASSWORD."""
    source = os.environ if env is None else env
    out = {key: source[key] for key in ("PATH", "HOME", "PLAYWRIGHT_BROWSERS_PATH", "LANG") if key in source}
    out["BASE_URL"] = scope.base_url
    out["PYTHONDONTWRITEBYTECODE"] = "1"
    for account in scope.accounts:
        out[f"{account.env_key}_USERNAME"] = account.username
        password = account.password(source)
        if password:
            out[f"{account.env_key}_PASSWORD"] = password
    return out


def parse_junit(xml_path: Path) -> list[dict[str, Any]]:
    if not xml_path.exists():
        return []
    tests = []
    for case in ET.parse(xml_path).getroot().iter("testcase"):  # noqa: S314 - local file
        file = case.get("file") or (case.get("classname") or "").replace(".", "/") + ".py"
        outcome, message = "passed", ""
        for tag in ("failure", "error", "skipped"):
            node = case.find(tag)
            if node is not None:
                outcome = {"failure": "failed", "error": "error", "skipped": "skipped"}[tag]
                message = (node.get("message") or node.text or "")[:1500]
                break
        cases = [p.get("value", "") for p in case.iter("property") if p.get("name") == "case"]
        tests.append(
            {
                "id": f"{file}::{case.get('name')}",
                "outcome": outcome,
                "message": message,
                "cases": cases,
                "duration_s": round(float(case.get("time") or 0), 2),
            }
        )
    return tests


class SuiteRunner:
    """Runs pytest on the generated suite, one execution at a time."""

    def __init__(self, scope: Scope, env: dict[str, str] | None = None, timeout_s: int = 900) -> None:
        self.scope = scope
        self.env = env
        self.timeout_s = timeout_s
        self._lock = asyncio.Lock()

    def resolve_targets(self, run: Run, paths: list[str] | None) -> list[str]:
        if not paths:
            return ["tests"]
        targets = []
        for raw in paths:
            file_part, _, test_name = raw.partition("::")
            path = suite_path(run.tests, file_part.removeprefix("tests/"))
            if not path.exists():
                raise ValueError(f"{raw!r} does not exist; write it with write_test first")
            rel = path.relative_to(run.suite).as_posix()
            targets.append(f"{rel}::{test_name}" if test_name else rel)
        return targets

    async def run(
        self, run: Run, paths: list[str] | None = None, keyword: str | None = None, label: str = "adhoc"
    ) -> dict[str, Any]:
        targets = self.resolve_targets(run, paths)
        async with self._lock:
            out = run.results / f"{stamp()}-{label}-{secrets.token_hex(2)}"
            out.mkdir(parents=True, exist_ok=True)
            junit = out / "junit.xml"
            command = [
                sys.executable,
                "-m",
                "pytest",
                *targets,
                "-p",
                "no:cacheprovider",
                f"--junitxml={junit}",
                f"--base-url={self.scope.base_url}",
                f"--output={out / 'artifacts'}",
                "-q",
                "-rN",
            ]
            if keyword:
                command += ["-k", keyword]
            started = time.monotonic()
            proc = await asyncio.create_subprocess_exec(
                *command,
                cwd=run.suite,
                env=suite_env(self.scope, self.env),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            timed_out = False
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=self.timeout_s)
            except TimeoutError:
                timed_out = True
                os.killpg(proc.pid, signal.SIGKILL)
                stdout, _ = await proc.communicate()
            output = redact(stdout.decode("utf-8", errors="replace"), self.scope, self.env)
            (out / "output.txt").write_text(output, encoding="utf-8")
            return {
                "exit_code": proc.returncode,
                "timed_out": timed_out,
                "elapsed_s": round(time.monotonic() - started, 1),
                "results_dir": out.relative_to(run.root).as_posix(),
                "tests": parse_junit(junit),
                "output_tail": output[-MAX_OUTPUT:],
            }

    async def stability(self, run: Run, repeat: int) -> dict[str, Any]:
        """Run the whole suite `repeat` times; classify each test as passing, flaky or failing."""
        executions = [await self.run(run, label=f"stability-{i + 1}") for i in range(max(1, repeat))]
        outcomes: dict[str, list[str]] = {}
        cases: dict[str, list[str]] = {}
        messages: dict[str, str] = {}
        for execution in executions:
            for test in execution["tests"]:
                outcomes.setdefault(test["id"], []).append(test["outcome"])
                cases[test["id"]] = test["cases"]
                if test["message"]:
                    messages[test["id"]] = test["message"]
        tests = []
        for test_id, seen in sorted(outcomes.items()):
            passed = sum(o in ("passed", "skipped") for o in seen)
            status = "passing" if passed == len(seen) else "failing" if passed == 0 else "flaky"
            tests.append(
                {
                    "id": test_id,
                    "status": status,
                    "outcomes": seen,
                    "cases": cases[test_id],
                    "message": messages.get(test_id, ""),
                }
            )
        return {
            "repeat": len(executions),
            "tests": tests,
            "executions": [
                {k: e[k] for k in ("exit_code", "timed_out", "elapsed_s", "results_dir")} for e in executions
            ],
        }
