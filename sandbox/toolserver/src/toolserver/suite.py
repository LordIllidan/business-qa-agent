"""Per-run workspace and the pytest-playwright regression suite runner.

A run lives in /out/<run_id>/ (bind-mounted to ./runs on the host):
    suite/          the generated regression suite - a standalone pytest-playwright project
    screenshots/    browser_screenshot output
    actions/        one JSONL log per browser session: every click/fill with its locator
    results/        junit XML, traces and screenshots of each suite execution
    downloads/      files saved by browser_download
"""

from __future__ import annotations

import asyncio
import configparser
import os
import re
import secrets
import shlex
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
from .scope import Account, Scope, parse_browsers

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
MAX_OUTPUT = 6_000
MOBILE = "chromium-mobile"
# pytest-playwright adds the browser to the test id: test_x[chromium], test_x[firefox-param]...
VARIANT_RE = re.compile(r"(?:^|-)(chromium-mobile|chromium|firefox|webkit)(?=-|$)")
# Options the runner sets itself (per pass), stripped from the suite's pytest.ini addopts.
RUNNER_OPTIONS = ("--browser", "--device")


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S")


@dataclass(frozen=True)
class Run:
    run_id: str
    root: Path

    seeded_from: str | None = None

    @classmethod
    def open(cls, out_dir: Path, run_id: str, template: Path, baseline: str | None = None) -> Run:
        """Create (or reopen) a run. With `baseline`, a run without tests starts from the
        baseline run's suite (incremental mode: maintain and extend an existing suite)."""
        if not RUN_ID_RE.match(run_id):
            raise ValueError(f"invalid run id {run_id!r}")
        if baseline is not None and not RUN_ID_RE.match(baseline):
            raise ValueError(f"invalid baseline run id {baseline!r}")
        run = cls(run_id=run_id, root=out_dir / run_id)
        if baseline is not None:
            source = out_dir / baseline / "suite"
            if baseline == run_id or not source.is_dir():
                raise ValueError(f"baseline run {baseline!r} has no suite")
            if not any(run.tests.rglob("test_*.py")):
                shutil.copytree(source, run.suite, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
                run = cls(run_id=run_id, root=run.root, seeded_from=baseline)
        for directory in (run.tests, run.screenshots, run.actions, run.results, run.downloads):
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

    @property
    def downloads(self) -> Path:
        return self.root / "downloads"


def suite_env(
    scope: Scope, env: dict[str, str] | None = None, accounts: dict[str, str] | None = None
) -> dict[str, str]:
    """Environment of a suite execution: base URL, mailbox and QA_<ROLE>_USERNAME / _PASSWORD.

    Each role gets its first account unless `accounts` maps the role to another account id
    (parallel sessions use separate accounts so their data does not collide)."""
    source = os.environ if env is None else env
    out = {key: source[key] for key in ("PATH", "HOME", "PLAYWRIGHT_BROWSERS_PATH", "LANG") if key in source}
    out["BASE_URL"] = scope.base_url
    out["PYTHONDONTWRITEBYTECODE"] = "1"
    if scope.mailbox_url:
        out["QA_MAILBOX_URL"] = scope.mailbox_url
    chosen: dict[str, Account] = {}
    for account in scope.accounts:
        chosen.setdefault(account.role, account)
    for role, account_id in (accounts or {}).items():
        account = next((a for a in scope.accounts if a.id == account_id), None)
        if account is None:
            raise ValueError(f"unknown account id {account_id!r} (known: {[a.id for a in scope.accounts]})")
        if account.role != role:
            raise ValueError(f"account {account_id!r} has role {account.role!r}, not {role!r}")
        chosen[role] = account
    for account in chosen.values():
        out[f"{account.env_key}_USERNAME"] = account.username
        password = account.password(source)
        if password:
            out[f"{account.env_key}_PASSWORD"] = password
    return out


def mobile_name(name: str) -> str:
    """Test name of the mobile pass: the [chromium] browser param becomes [chromium-mobile]; a test
    without a browser param (no page fixture) gets one, so ids of both passes stay distinct."""
    match = re.fullmatch(r"(.*)\[(.*)\]", name)
    if not match:
        return f"{name}[{MOBILE}]"
    params = match.group(2)
    replaced, count = re.subn(r"(?:^|(?<=-))chromium(?=-|$)", MOBILE, params, count=1)
    return f"{match.group(1)}[{replaced if count else params + '-' + MOBILE}]"


def variant_of(test_id: str) -> str:
    """chromium / firefox / webkit / chromium-mobile from the trailing [..] of a test id; "" when the
    test has no browser param (e.g. an API-only test without the page fixture)."""
    match = re.search(r"\[([^\[\]]*)\]$", test_id)
    found = VARIANT_RE.search(match.group(1)) if match else None
    return found.group(1) if found else ""


def ini_addopts(suite: Path) -> list[str] | None:
    """The suite's pytest.ini addopts without --browser/--device (the runner sets them per pass);
    None when pytest.ini has no addopts."""
    ini = suite / "pytest.ini"
    if not ini.exists():
        return None
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(ini.read_text(encoding="utf-8"))
    except configparser.Error:
        return None
    if not parser.has_option("pytest", "addopts"):
        return None
    tokens = shlex.split(parser.get("pytest", "addopts"))
    out: list[str] = []
    skip = False
    for token in tokens:
        if skip:
            skip = False
            continue
        if token in RUNNER_OPTIONS:
            skip = True
            continue
        if token.startswith(tuple(f"{o}=" for o in RUNNER_OPTIONS)):
            continue
        out.append(token)
    return out


def parse_junit(xml_path: Path, mobile: bool = False) -> list[dict[str, Any]]:
    """Per-test results; `mobile` marks the device pass (ids get the chromium-mobile variant)."""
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
        name = case.get("name") or ""
        test_id = f"{file}::{mobile_name(name) if mobile else name}"
        tests.append(
            {
                "id": test_id,
                "variant": variant_of(test_id),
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

    def passes(self, browsers: list[str] | None = None, device: str | None = None) -> list[dict[str, Any]]:
        """Executions of one suite run: all browsers in one pytest call, plus the mobile pass.
        `browsers`/`device` override target.yaml; device "" disables the mobile pass."""
        names = parse_browsers(browsers) if browsers is not None else list(self.scope.browsers)
        mobile = self.scope.mobile_device if device is None else (device.strip() or None)
        out: list[dict[str, Any]] = [{"name": "desktop", "browsers": names, "device": None}]
        if mobile:
            out.append({"name": "mobile", "browsers": ["chromium"], "device": mobile})
        return out

    async def run(
        self,
        run: Run,
        paths: list[str] | None = None,
        keyword: str | None = None,
        label: str = "adhoc",
        accounts: dict[str, str] | None = None,
        browsers: list[str] | None = None,
        device: str | None = None,
    ) -> dict[str, Any]:
        targets = self.resolve_targets(run, paths)
        env = suite_env(self.scope, self.env, accounts)
        passes = self.passes(browsers, device)
        async with self._lock:
            out = run.results / f"{stamp()}-{label}-{secrets.token_hex(2)}"
            out.mkdir(parents=True, exist_ok=True)
            addopts = ini_addopts(run.suite)
            started = time.monotonic()
            tests: list[dict[str, Any]] = []
            outputs: list[str] = []
            exit_code: int | None = 0
            timed_out = False
            for spec in passes:
                mobile = spec["device"] is not None
                suffix = "-mobile" if mobile else ""
                junit = out / f"junit{suffix}.xml"
                command = [
                    sys.executable,
                    "-m",
                    "pytest",
                    *targets,
                    "-p",
                    "no:cacheprovider",
                    f"--junitxml={junit}",
                    f"--base-url={self.scope.base_url}",
                    f"--output={out / ('artifacts' + suffix)}",
                    "-q",
                    "-rN",
                ]
                if addopts is not None:
                    command += ["-o", f"addopts={shlex.join(addopts)}"]
                for browser in spec["browsers"]:
                    command += ["--browser", browser]
                if mobile:
                    command += ["--device", spec["device"]]
                if keyword:
                    command += ["-k", keyword]
                code, output, expired = await self._pytest(command, run.suite, env)
                timed_out = timed_out or expired
                if exit_code == 0 or exit_code is None:
                    exit_code = code
                (out / f"output{suffix}.txt").write_text(output, encoding="utf-8")
                header = f"== {spec['name']}: {', '.join(spec['browsers'])}" + (
                    f" ({spec['device']})" if mobile else ""
                )
                outputs.append(f"{header}\n{output}" if len(passes) > 1 else output)
                tests += parse_junit(junit, mobile=mobile)
            output = "\n".join(outputs)
            return {
                "exit_code": exit_code,
                "timed_out": timed_out,
                "elapsed_s": round(time.monotonic() - started, 1),
                "results_dir": out.relative_to(run.root).as_posix(),
                "tests": tests,
                "output_tail": output[-MAX_OUTPUT:],
                "variants": [b for spec in passes for b in ([MOBILE] if spec["device"] else spec["browsers"])],
                "device": next((spec["device"] for spec in passes if spec["device"]), None),
            }

    async def _pytest(self, command: list[str], cwd: Path, env: dict[str, str]) -> tuple[int | None, str, bool]:
        proc = await asyncio.create_subprocess_exec(
            *command,
            cwd=cwd,
            env=env,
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
        return proc.returncode, redact(stdout.decode("utf-8", errors="replace"), self.scope, self.env), timed_out

    async def stability(self, run: Run, repeat: int) -> dict[str, Any]:
        """Run the whole suite `repeat` times; classify each test as passing, flaky or failing."""
        executions = [await self.run(run, label=f"stability-{i + 1}") for i in range(max(1, repeat))]
        outcomes: dict[str, list[str]] = {}
        cases: dict[str, list[str]] = {}
        messages: dict[str, str] = {}
        variants: dict[str, str] = {}
        for execution in executions:
            for test in execution["tests"]:
                outcomes.setdefault(test["id"], []).append(test["outcome"])
                cases[test["id"]] = test["cases"]
                variants[test["id"]] = test.get("variant") or variant_of(test["id"])
                if test["message"]:
                    messages[test["id"]] = test["message"]
        tests = []
        for test_id, seen in sorted(outcomes.items()):
            passed = sum(o in ("passed", "skipped") for o in seen)
            status = "passing" if passed == len(seen) else "failing" if passed == 0 else "flaky"
            tests.append(
                {
                    "id": test_id,
                    "variant": variants[test_id],
                    "status": status,
                    "outcomes": seen,
                    "cases": cases[test_id],
                    "message": messages.get(test_id, ""),
                }
            )
        return {
            "repeat": len(executions),
            "variants": executions[0].get("variants", []),
            "tests": tests,
            "executions": [
                {k: e[k] for k in ("exit_code", "timed_out", "elapsed_s", "results_dir")} for e in executions
            ],
        }
