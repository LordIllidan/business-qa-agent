"""MCP tool server running inside the sandbox container.

The agent container reaches it over streamable HTTP with a shared bearer token. Everything
that touches the application under test goes through here: the browser, the regression
suite and its execution. Passwords live only in this container (.env.credentials); the model
refers to them as ${secret:<role>} and never sees them.

Besides /mcp, REST endpoints serve the deterministic parts of the LangGraph pipeline:
    POST /api/run    {"run_id": "...", "baseline": null}  activate a run directory (/out/<run_id>);
                                                          a baseline run seeds an empty suite
    POST /api/suite  {"repeat": 2}       run the whole suite N times (stability)
    POST /api/lint   {}                  static checks of the suite (tests, case ids, findings)
    POST /api/reset  {}                  call the target's reset hook (known application state)
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from playwright.async_api import Error as PlaywrightError

from . import a11y
from .browser import ActionLog, BrowserPool, describe, visible_text
from .guard import check_action, check_url, expand_secrets, redact, secrets_of, suite_path
from .lint import lint_source, lint_suite
from .mailbox import Mailbox
from .scope import Scope
from .suite import Run, SuiteRunner, stamp

SCOPE = Scope.load(os.environ.get("TARGET_FILE", "/config/target.yaml"))
RESOLVED = SCOPE.resolve()
OUT = Path(os.environ.get("OUT_DIR", "/out"))
SUITE_TEMPLATE = Path(os.environ.get("SUITE_TEMPLATE", "/opt/suite-template"))
POOL = BrowserPool(SCOPE, RESOLVED, locale=os.environ.get("QA_LOCALE", "pl-PL"))
RUNNER = SuiteRunner(SCOPE)
MAILBOX = Mailbox(SCOPE.mailbox_url) if SCOPE.mailbox_url else None
MAX_FILE = 60_000
MAX_BODY = 4_000
TEXT_SUFFIXES = {".csv", ".txt", ".json", ".xml", ".md", ".html", ".tsv"}


class _State:
    run: Run | None = None


STATE = _State()


def current_run() -> Run:
    if STATE.run is None:
        STATE.run = Run.open(OUT, f"adhoc-{stamp()}", SUITE_TEMPLATE)
    return STATE.run


async def activate(run_id: str, baseline: str | None = None) -> Run:
    await POOL.reset_all()
    STATE.run = Run.open(OUT, run_id, SUITE_TEMPLATE, baseline=baseline)
    return STATE.run


def _reset_request() -> dict[str, Any]:
    hook = SCOPE.reset
    if hook is None:
        return {"skipped": True}
    reason = check_url(hook.url, SCOPE, RESOLVED)
    if reason:
        return {"error": reason}
    if not hook.url.startswith(("http://", "https://")):
        return {"error": f"reset url must be http(s): {hook.url!r}"}
    request = urllib.request.Request(hook.url, method=hook.method, data=b"" if hook.method != "GET" else None)  # noqa: S310
    token = hook.token()
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - scheme checked above
            return {"status": response.status}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code}
    except (urllib.error.URLError, OSError) as exc:
        return {"error": redact(f"{type(exc).__name__}: {exc}", SCOPE)}


async def reset_application() -> dict[str, Any]:
    """Call the target's reset hook (target.yaml `reset`), if configured."""
    return await asyncio.to_thread(_reset_request)


INSTRUCTIONS = """\
QA sandbox: a headless Chromium (Playwright) that can reach only the application under test,
and the regression suite (pytest + pytest-playwright) generated for it.
- Browser: browser_open -> browser_snapshot -> act on [ref=eN] refs (click/fill/select/check/press).
  Refs go stale after the page changes; every action returns a fresh snapshot.
  Use a separate `session` per role or parallel flow (e.g. "customer", "admin").
- Every action is logged with an action id and the resilient Playwright locator for the element;
  reuse those locators in tests and cite action ids as evidence.
- Passwords: type ${secret:<role>} (e.g. ${secret:customer}); the sandbox substitutes the real value.
- Suite: write_test / read_test / list_tests / run_tests / lint_tests. Tests read credentials with
  the `account` fixture and use relative URLs (page.goto("/cart")); the base URL is configured.
- Beyond the screen: browser_download (files), browser_fetch (API calls with the session's
  cookies), mail_list / mail_read (the test mailbox, when configured).
- Accessibility: browser_a11y runs axe-core (WCAG 2.1 A/AA) on the current page; tests assert the
  same with the `axe` fixture (axe.assert_clean(page)).
- Mobile: browser_device(device="iPhone 13") emulates a phone in that session ("" = desktop).
  run_tests runs every browser of target.yaml (+ the mobile device); ids end with [<variant>].
"""

mcp = MCPServer("sandbox", instructions=INSTRUCTIONS)


def _ok(payload: dict[str, Any]) -> str:
    return redact(json.dumps(payload, indent=2, ensure_ascii=False), SCOPE)


async def _act(session: str, kind: str, ref: str | None, operation, value: str | None = None) -> str:  # noqa: ANN001
    """Run one element action with throttling, forbidden-action check, logging and a fresh snapshot."""
    browser = await POOL.session(session)
    page = browser.page
    locator = page.get_by_ref(ref) if ref else None
    code = await describe(locator) if locator else ""
    if locator is not None and kind in ("click", "press", "download"):
        reason = check_action(f"{code} {await visible_text(locator)}", SCOPE)
        if reason:
            return reason
    await POOL.throttle()
    url_before = page.url
    error = ""
    try:
        await operation(page, locator)
        await POOL.settle(browser.page)
    except (PlaywrightError, ValueError) as exc:
        error = redact(str(exc).splitlines()[0][:400], SCOPE)
    log = ActionLog(current_run().actions, session)
    action_id = log.write(
        {
            "kind": kind,
            "locator": code,
            "value": value,
            "url_before": url_before,
            "url_after": browser.page.url,
            "error": error,
        }
    )
    head = f"action={action_id} locator={code or '-'}" + (f"\nERROR: {error}" if error else "")
    return head + "\n\n" + await POOL.snapshot(browser)


@mcp.tool()
async def scope_info() -> str:
    """Show the target: base URL, allowed hosts, excluded paths, forbidden actions and account roles."""
    run = current_run()
    return _ok(
        {
            "name": SCOPE.name,
            "base_url": SCOPE.base_url,
            "hostnames": sorted(SCOPE.hostnames),
            "networks": [str(n) for n in RESOLVED],
            "exclude_paths": SCOPE.exclude_paths,
            "forbidden_actions": [p.pattern for p in SCOPE.forbidden_actions],
            "accounts": [
                {
                    "id": a.id,
                    "role": a.role,
                    "username": a.username,
                    "password": f"${{secret:{a.id}}}" if a.password() else None,
                }
                for a in SCOPE.accounts
            ],
            "mailbox": SCOPE.mailbox_url,
            "reset_hook": bool(SCOPE.reset),
            "browsers": SCOPE.browsers,
            "mobile_device": SCOPE.mobile_device,
            "run": run.run_id,
        }
    )


@mcp.tool()
async def browser_open(url: str, session: str = "main") -> str:
    """Navigate the session's tab to an in-scope URL (absolute, or a path relative to the base URL)."""
    if url.startswith("/"):
        url = SCOPE.base_url + url
    reason = check_url(url, SCOPE, RESOLVED)
    if reason:
        return reason

    async def go(page, _):  # noqa: ANN001, ANN202
        await page.goto(url, wait_until="domcontentloaded", timeout=30_000)

    return await _act(session, "goto", None, go, value=url)


@mcp.tool()
async def browser_snapshot(session: str = "main", selector: str | None = None) -> str:
    """Accessibility snapshot of the current page with [ref=eN] refs. `selector` (CSS) zooms in."""
    browser = await POOL.session(session)
    try:
        return await POOL.snapshot(browser, selector)
    except PlaywrightError as exc:
        return f"ERROR: {str(exc).splitlines()[0][:400]}"


@mcp.tool()
async def browser_click(ref: str, session: str = "main") -> str:
    """Click the element with this ref from the latest snapshot."""

    async def click(_, locator):  # noqa: ANN001, ANN202
        await locator.click(timeout=10_000)

    return await _act(session, "click", ref, click)


@mcp.tool()
async def browser_fill(ref: str, value: str, session: str = "main") -> str:
    """Clear and type into a text field. Use ${secret:<role>} for passwords."""
    try:
        real = expand_secrets(value, SCOPE)
    except ValueError as exc:
        return f"ERROR: {exc}"

    async def fill(_, locator):  # noqa: ANN001, ANN202
        await locator.fill(real, timeout=10_000)

    return await _act(session, "fill", ref, fill, value=value)


@mcp.tool()
async def browser_select(ref: str, values: list[str], session: str = "main") -> str:
    """Select option(s) of a <select> by value or label."""

    async def select(_, locator):  # noqa: ANN001, ANN202
        await locator.select_option(values, timeout=10_000)

    return await _act(session, "select", ref, select, value=json.dumps(values, ensure_ascii=False))


@mcp.tool()
async def browser_check(ref: str, checked: bool = True, session: str = "main") -> str:
    """Check or uncheck a checkbox / radio."""

    async def check(_, locator):  # noqa: ANN001, ANN202
        await locator.set_checked(checked, timeout=10_000)

    return await _act(session, "check" if checked else "uncheck", ref, check)


@mcp.tool()
async def browser_press(key: str, ref: str | None = None, session: str = "main") -> str:
    """Press a key (Enter, Tab, Escape, ArrowDown...), on an element when ref is given."""

    async def press(page, locator):  # noqa: ANN001, ANN202
        if locator is not None:
            await locator.press(key, timeout=10_000)
        else:
            await page.keyboard.press(key)

    return await _act(session, "press", ref, press, value=key)


@mcp.tool()
async def browser_back(session: str = "main") -> str:
    """Go back in the session's history."""

    async def back(page, _):  # noqa: ANN001, ANN202
        await page.go_back(timeout=15_000)

    return await _act(session, "back", None, back)


@mcp.tool()
async def browser_screenshot(name: str, session: str = "main", full_page: bool = False) -> str:
    """Save a PNG screenshot as evidence; returns its path relative to the run directory."""
    browser = await POOL.session(session)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in name)[:60] or "shot"
    path = current_run().screenshots / f"{stamp()}-{session}-{safe}.png"
    await browser.page.screenshot(path=path, full_page=full_page)
    return path.relative_to(current_run().root).as_posix()


@mcp.tool()
async def browser_observations(session: str = "main", last: int = 30) -> str:
    """Recent document/XHR/fetch requests with status codes, console errors and blocked requests.
    Use it to learn the API behind a screen and to spot hidden failures (5xx, JS errors)."""
    browser = await POOL.session(session)
    last = max(1, min(last, 200))
    return _ok(
        {
            "url": browser.page.url,
            "network": list(browser.network)[-last:],
            "console": list(browser.console)[-last:],
            "blocked": list(browser.blocked)[-last:],
        }
    )


@mcp.tool()
async def browser_actions(session: str = "main", last: int = 40) -> str:
    """The session's recorded actions (id, kind, locator, value, URLs) - the raw material for tests."""
    return _ok({"actions": ActionLog(current_run().actions, session).tail(max(1, min(last, 300)))})


@mcp.tool()
async def browser_download(ref: str, session: str = "main") -> str:
    """Click an element that downloads a file (export, invoice, CSV); the file is saved in the run.
    Returns path, filename, size and a text preview (CSV/TXT/JSON as text, PDF text extracted)."""
    run = current_run()
    saved: dict[str, Any] = {}

    async def download(page, locator):  # noqa: ANN001, ANN202
        async with page.expect_download(timeout=30_000) as info:
            await locator.click(timeout=10_000)
        file = await info.value
        name = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in file.suggested_filename)[:80] or "file"
        path = run.downloads / f"{stamp()}-{name.lstrip('.')}"
        await file.save_as(path)
        saved.update(path=path, filename=file.suggested_filename)

    result = await _act(session, "download", ref, download)
    if "path" not in saved:
        return result
    path: Path = saved["path"]
    return _ok(
        {
            "path": path.relative_to(run.root).as_posix(),
            "filename": saved["filename"],
            "size": path.stat().st_size,
            "text_preview": _preview(path),
            "action": result.split("\n", 1)[0],
        }
    )


def _preview(path: Path) -> str:
    suffix = path.suffix.lower()
    try:
        if suffix in TEXT_SUFFIXES:
            return path.read_bytes()[: MAX_BODY * 4].decode("utf-8-sig", errors="replace")[:MAX_BODY]
        if suffix == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(path)
            return "\n".join(page.extract_text() or "" for page in reader.pages[:10])[:MAX_BODY]
    except Exception as exc:  # noqa: BLE001 - a preview never fails the download
        return f"(no preview: {type(exc).__name__})"
    return ""


@mcp.tool()
async def browser_fetch(
    url: str,
    method: str = "GET",
    session: str = "main",
    form: dict[str, str] | None = None,
    json_body: str | None = None,
) -> str:
    """HTTP call with the session's cookies (same login as the browser): check an API behind a
    screen, or verify state the UI does not show. Redirects are not followed (see `location`)."""
    browser = await POOL.session(session)
    if url.startswith("/"):
        url = SCOPE.base_url + url
    method = method.upper()
    reason = check_url(url, SCOPE, RESOLVED)
    if not reason and method not in ("GET", "HEAD"):
        reason = check_action(f"{method} {url}", SCOPE)
    if reason:
        return reason
    try:
        real_form = {k: expand_secrets(v, SCOPE) for k, v in (form or {}).items()} or None
        real_body = expand_secrets(json_body, SCOPE) if json_body is not None else None
    except ValueError as exc:
        return f"ERROR: {exc}"
    await POOL.throttle()
    status: int | str = "failed"
    payload: dict[str, Any] = {"method": method, "url": url}
    error = ""
    try:
        kwargs: dict[str, Any] = {"method": method, "max_redirects": 0, "fail_on_status_code": False, "timeout": 30_000}
        if real_form is not None:
            kwargs["form"] = real_form
        elif real_body is not None:
            kwargs["data"] = real_body
            kwargs["headers"] = {"Content-Type": "application/json"}
        response = await browser.context.request.fetch(url, **kwargs)
        status = response.status
        try:
            body = await response.text()
        except PlaywrightError:
            body = "(binary body)"
        payload.update(
            status=status,
            content_type=response.headers.get("content-type", ""),
            location=response.headers.get("location", ""),
            body=body[:MAX_BODY] + ("\n... [truncated]" if len(body) > MAX_BODY else ""),
        )
    except PlaywrightError as exc:
        error = str(exc).splitlines()[0][:400]
        payload["error"] = error
    action_id = ActionLog(current_run().actions, session).write(
        {
            "kind": "fetch",
            "locator": "",
            "value": f"{method} {url}" + (f" {json.dumps(form, ensure_ascii=False)}" if form else ""),
            "url_before": browser.page.url,
            "url_after": browser.page.url,
            "status": status,
            "error": redact(error, SCOPE),
        }
    )
    return _ok({"action": action_id, **payload})


@mcp.tool()
async def mail_list(to: str | None = None, last: int = 10) -> str:
    """Latest e-mails in the test mailbox (optionally only to one address): id, from, to, subject."""
    if MAILBOX is None:
        return "no mailbox configured (target.yaml `mailbox: {url: ...}`); e-mails cannot be checked here"
    try:
        return _ok({"messages": await MAILBOX.list(to, last)})
    except (OSError, ValueError) as exc:
        return f"ERROR: {type(exc).__name__}: {exc}"


@mcp.tool()
async def mail_read(message_id: str) -> str:
    """Read one e-mail of the test mailbox: headers, plain text, attachment names."""
    if MAILBOX is None:
        return "no mailbox configured (target.yaml `mailbox: {url: ...}`); e-mails cannot be checked here"
    try:
        return _ok(await MAILBOX.read(message_id))
    except (OSError, ValueError) as exc:
        return f"ERROR: {type(exc).__name__}: {exc}"


_AXE: dict[str, str] = {}


def _axe_source() -> str | None:
    path = a11y.axe_path(SUITE_TEMPLATE)
    if "js" not in _AXE:
        if not path.exists():
            return None
        _AXE["js"] = path.read_text(encoding="utf-8")
    return _AXE["js"]


@mcp.tool()
async def browser_a11y(session: str = "main", selector: str | None = None, tags: list[str] | None = None) -> str:
    """Accessibility check of the current page with axe-core: violations with rule id, impact
    (minor..critical), help text and URL, element count and a few target selectors with HTML.
    Default tags: WCAG 2.0/2.1 A and AA. `selector` (CSS) limits the check to a part of the page."""
    source = _axe_source()
    if source is None:
        return f"ERROR: axe-core not found at {a11y.axe_path(SUITE_TEMPLATE)} (vendored at image build time)"
    browser = await POOL.session(session)
    page = browser.page
    try:
        if not await page.evaluate("typeof window.axe === 'object'"):
            await page.evaluate(source)
        violations = await page.evaluate(a11y.RUN_JS, [selector, list(tags or a11y.DEFAULT_TAGS)])
    except PlaywrightError as exc:
        return f"ERROR: {redact(str(exc).splitlines()[0][:400], SCOPE)}"
    return redact(a11y.summarize(violations, page.url), SCOPE)


@mcp.tool()
async def browser_device(session: str = "main", device: str = "") -> str:
    """Emulate a Playwright device in this session (e.g. "iPhone 13", "Pixel 7", "iPad Mini"):
    viewport, user agent, touch and pixel ratio. "" restores the desktop (1366x768). Cookies
    (login) carry over and the current page is reopened; returns a fresh snapshot."""
    try:
        browser = await POOL.set_device(session, device)
    except ValueError as exc:
        return f"ERROR: {exc}"
    viewport = browser.page.viewport_size or {}
    head = f"device={browser.device or 'desktop'} viewport={viewport.get('width')}x{viewport.get('height')}"
    try:
        return head + "\n\n" + await POOL.snapshot(browser)
    except PlaywrightError as exc:
        return head + f"\nERROR: {str(exc).splitlines()[0][:400]}"


@mcp.tool()
async def browser_reset(session: str = "main") -> str:
    """Close the session's browser context: cookies, storage and login state are gone."""
    await POOL.reset(session)
    return f"session {session!r} reset"


@mcp.tool()
async def write_test(path: str, content: str) -> str:
    """Write a file of the regression suite under tests/ (test_<feature>.py, or a helper such as
    pages/cart.py). conftest.py at the suite root provides the `account` fixture."""
    try:
        target = suite_path(current_run().tests, path)
    except ValueError as exc:
        return f"ERROR: {exc}"
    if len(content) > MAX_FILE:
        return f"ERROR: file too large ({len(content)} > {MAX_FILE} chars); split it"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent != current_run().tests and not (target.parent / "__init__.py").exists():
        (target.parent / "__init__.py").write_text("", encoding="utf-8")
    target.write_text(content, encoding="utf-8")
    rel = target.relative_to(current_run().tests).as_posix()
    findings = lint_source(f"tests/{rel}", content, secrets_of(SCOPE), SCOPE.base_url)
    lint = "\n".join(
        f"- {f['severity']} {f['rule']} line {f['line']}{' (' + f['test'] + ')' if f['test'] else ''}: {f['message']}"
        for f in findings
    )
    return redact(f"wrote tests/{rel} ({len(content)} chars)\nlint: " + (f"\n{lint}" if lint else "ok"), SCOPE)


@mcp.tool()
async def read_test(path: str) -> str:
    """Read a file of the suite: tests/<path>, or ../conftest.py for the shared fixtures."""
    run = current_run()
    if path.strip("./") in ("conftest.py", "../conftest.py", "pytest.ini"):
        target = run.suite / Path(path).name
    else:
        try:
            target = suite_path(run.tests, path.removeprefix("tests/"))
        except ValueError as exc:
            return f"ERROR: {exc}"
    if not target.exists():
        return f"ERROR: {path} does not exist"
    return target.read_text(encoding="utf-8")


@mcp.tool()
async def list_tests() -> str:
    """List the suite's files under tests/."""
    run = current_run()
    files = sorted(p.relative_to(run.tests).as_posix() for p in run.tests.rglob("*.py") if p.name != "__init__.py")
    return _ok({"files": files})


@mcp.tool()
async def run_tests(
    paths: list[str] | None = None,
    keyword: str | None = None,
    accounts: dict[str, str] | None = None,
    browsers: list[str] | None = None,
    device: str | None = None,
) -> str:
    """Run suite tests (e.g. ["test_cart.py"] or ["test_cart.py::test_discount_once"]); all when empty.
    `accounts` maps role -> account id (e.g. {"customer": "customer-2"}) so tests log in with the
    account assigned to your session. `browsers` (chromium/firefox/webkit) and `device` (a
    Playwright device for an extra chromium-mobile pass, "" = none) override target.yaml.
    Returns per-test outcome, variant and failure message; ids end with [<variant>]; traces of
    failures are kept under results/."""
    try:
        if device and device.strip() not in await POOL.devices():
            raise ValueError(f"unknown device {device!r}")
        result = await RUNNER.run(current_run(), paths, keyword, accounts=accounts, browsers=browsers, device=device)
    except ValueError as exc:
        return f"ERROR: {exc}"
    return _ok(result)


@mcp.tool()
async def lint_tests() -> str:
    """Static checks of the whole suite: every test with its case ids, and findings (errors must be
    fixed: no case marker, no assertion, sleeps, XPath, hard-coded secrets, syntax)."""
    return _ok(lint_suite(current_run(), SCOPE))


class Gateway:
    """ASGI wrapper: bearer auth for everything but /healthz, plus the two REST endpoints."""

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["path"] == "/healthz":
            await _respond(send, 200, {"status": "ok"})
            return
        auth = dict(scope["headers"]).get(b"authorization", b"")
        if not hmac.compare_digest(auth, self.expected):
            await _respond(send, 401, {"error": "unauthorized"})
            return
        if scope["path"] in ("/api/run", "/api/suite", "/api/lint", "/api/reset"):
            await self._api(scope, receive, send)
            return
        await self.app(scope, receive, send)

    async def _api(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["method"] != "POST":
            await _respond(send, 405, {"error": "POST only"})
            return
        try:
            body = await _read_json(receive)
            if scope["path"] == "/api/run":
                baseline = body.get("baseline")
                run = await activate(str(body["run_id"]), str(baseline) if baseline else None)
                await _respond(
                    send, 200, {"run_id": run.run_id, "suite": str(run.suite), "seeded_from": run.seeded_from}
                )
            elif scope["path"] == "/api/lint":
                await _respond(send, 200, json.loads(redact(json.dumps(lint_suite(current_run(), SCOPE)), SCOPE)))
            elif scope["path"] == "/api/reset":
                await _respond(send, 200, await reset_application())
            else:
                result = await RUNNER.stability(current_run(), int(body.get("repeat", 2)))
                await _respond(send, 200, json.loads(redact(json.dumps(result), SCOPE)))
        except (KeyError, ValueError) as exc:
            await _respond(send, 400, {"error": str(exc)})


async def _read_json(receive: Any) -> dict[str, Any]:
    body = b""
    while True:
        message = await receive()
        body += message.get("body", b"")
        if not message.get("more_body"):
            break
    data = json.loads(body or b"{}")
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


async def _respond(send: Any, status: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload).encode()
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": body})


def main() -> None:
    token = os.environ.get("SANDBOX_TOKEN", "")
    if len(token) < 16:
        raise SystemExit("SANDBOX_TOKEN must be set (>= 16 chars)")
    app = mcp.streamable_http_app(
        host="0.0.0.0",  # noqa: S104 - container-internal, bearer-protected
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    uvicorn.run(
        Gateway(app, token),
        host=os.environ.get("TOOLSERVER_HOST", "0.0.0.0"),  # noqa: S104
        port=int(os.environ.get("TOOLSERVER_PORT", "8000")),
        log_level="info",
    )


if __name__ == "__main__":
    main()
