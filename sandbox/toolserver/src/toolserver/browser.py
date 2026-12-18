"""Headless Chromium driven through Playwright, one isolated context per named session.

The model sees pages as accessibility snapshots with refs (`aria_snapshot(mode="ai")`), acts
on refs, and every action is logged with the resilient locator Playwright derives from the
ref (`Locator.normalize()`, the same one codegen would write). The generated regression
tests reuse those locators, so what the agent clicked is what the test clicks.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from playwright.async_api import (
    Browser,
    BrowserContext,
    ConsoleMessage,
    Locator,
    Page,
    Playwright,
    Request,
    Response,
    Route,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError

from .guard import check_url, redact
from .scope import IPNetwork, Scope

MAX_SNAPSHOT = 14_000
DESKTOP_VIEWPORT = {"width": 1366, "height": 768}
# Keys of a Playwright device descriptor that browser.new_context accepts.
DEVICE_KEYS = ("viewport", "screen", "user_agent", "device_scale_factor", "is_mobile", "has_touch")
SETTLE_MS = 3_000
TRACKED_RESOURCES = {"document", "xhr", "fetch"}


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [{len(text) - limit} chars truncated - use browser_snapshot(selector=...) to zoom in]"


@dataclass
class BrowserSession:
    name: str
    context: BrowserContext
    page: Page
    network: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=200))
    console: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=100))
    blocked: deque[str] = field(default_factory=lambda: deque(maxlen=50))
    action_count: int = 0
    device: str = ""


class BrowserPool:
    def __init__(
        self,
        scope: Scope,
        resolved: list[IPNetwork],
        env: dict[str, str] | None = None,
        locale: str = "pl-PL",
    ) -> None:
        self.scope = scope
        self.resolved = resolved
        self.env = env
        self.locale = locale
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._sessions: dict[str, BrowserSession] = {}
        # Device emulated per session name (browser_device); survives browser_reset of the session.
        self._devices: dict[str, str] = {}
        self._lock = asyncio.Lock()
        self._min_interval = 60.0 / max(scope.actions_per_minute, 1)
        self._last_action = 0.0

    async def _ensure_browser(self) -> Browser:
        if self._browser is None or not self._browser.is_connected():
            self._playwright = self._playwright or await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(headless=True)
        return self._browser

    async def session(self, name: str) -> BrowserSession:
        async with self._lock:
            existing = self._sessions.get(name)
            if existing and not existing.page.is_closed():
                return existing
            return await self._create(name)

    async def _create(self, name: str, storage_state: Any = None) -> BrowserSession:
        """New context for a session (caller holds the lock): route guard, watchers, device."""
        browser = await self._ensure_browser()
        device = self._devices.get(name, "")
        options: dict[str, Any] = {"viewport": DESKTOP_VIEWPORT}
        if device:
            descriptor = (await self.devices())[device]
            options = {key: descriptor[key] for key in DEVICE_KEYS if key in descriptor}
        context = await browser.new_context(
            **options, locale=self.locale, ignore_https_errors=True, storage_state=storage_state
        )
        page = await context.new_page()
        session = BrowserSession(name=name, context=context, page=page, device=device)
        await context.route("**/*", self._router(session))
        context.on("page", lambda p: self._adopt(session, p))
        self._watch(session, page)
        self._sessions[name] = session
        return session

    async def devices(self) -> dict[str, dict[str, Any]]:
        """Playwright's device descriptors ("iPhone 13", "Pixel 7", ...)."""
        self._playwright = self._playwright or await async_playwright().start()
        return self._playwright.devices

    async def set_device(self, name: str, device: str) -> BrowserSession:
        """Recreate the session's context emulating `device` ("" = desktop 1366x768). Cookies and
        local storage carry over and the current URL is reopened, so a login survives the switch."""
        device = device.strip()
        if device:
            known = await self.devices()
            if device not in known:
                hint = ", ".join(sorted(d for d in known if "landscape" not in d)[:12])
                raise ValueError(f"unknown device {device!r}; e.g. {hint}")
        async with self._lock:
            old = self._sessions.pop(name, None)
            url, state = "", None
            if old is not None:
                url = "" if old.page.is_closed() else old.page.url
                try:
                    state = await old.context.storage_state()
                except PlaywrightError:
                    state = None
                await old.context.close()
            if device:
                self._devices[name] = device
            else:
                self._devices.pop(name, None)
            session = await self._create(name, storage_state=state)
        if url.startswith(("http://", "https://")):
            try:
                await session.page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            except PlaywrightError:
                pass  # the snapshot shows where the page ended up
        return session

    async def reset(self, name: str) -> None:
        async with self._lock:
            session = self._sessions.pop(name, None)
        if session:
            await session.context.close()

    async def reset_all(self) -> None:
        """Close every session and forget emulated devices (a new run starts on desktop)."""
        for name in list(self._sessions):
            await self.reset(name)
        self._devices.clear()

    async def stop(self) -> None:
        await self.reset_all()
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()
        self._browser = self._playwright = None

    def _router(self, session: BrowserSession):  # noqa: ANN202 - Playwright route handler
        async def handle(route: Route) -> None:
            reason = check_url(route.request.url, self.scope, self.resolved)
            if reason:
                session.blocked.append(f"{route.request.method} {route.request.url}: {reason}")
                await route.abort("blockedbyclient")
            else:
                await route.continue_()

        return handle

    def _adopt(self, session: BrowserSession, page: Page) -> None:
        """A popup or target=_blank tab becomes the session's current page."""
        session.page = page
        self._watch(session, page)

    def _watch(self, session: BrowserSession, page: Page) -> None:
        def on_console(message: ConsoleMessage) -> None:
            if message.type in ("error", "warning"):
                session.console.append({"type": message.type, "text": message.text[:500], "url": page.url})

        def on_page_error(error: Exception) -> None:
            session.console.append({"type": "pageerror", "text": str(error)[:500], "url": page.url})

        def on_response(response: Response) -> None:
            request = response.request
            if request.resource_type in TRACKED_RESOURCES:
                session.network.append(
                    {
                        "method": request.method,
                        "url": request.url,
                        "status": response.status,
                        "type": request.resource_type,
                    }
                )

        def on_failed(request: Request) -> None:
            if request.resource_type in TRACKED_RESOURCES:
                session.network.append(
                    {"method": request.method, "url": request.url, "status": "failed", "error": request.failure or ""}
                )

        page.on("console", on_console)
        page.on("pageerror", on_page_error)
        page.on("response", on_response)
        page.on("requestfailed", on_failed)

    async def throttle(self) -> None:
        delay = self._last_action + self._min_interval - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self._last_action = time.monotonic()

    async def settle(self, page: Page) -> None:
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=10_000)
            await page.wait_for_load_state("networkidle", timeout=SETTLE_MS)
        except PlaywrightError:
            pass  # long-polling apps never go idle; the snapshot shows what is there

    async def snapshot(self, session: BrowserSession, selector: str | None = None) -> str:
        page = session.page
        target = page.locator(selector) if selector else page
        tree = await target.aria_snapshot(mode="ai")
        errors = sum(1 for c in session.console if c["type"] in ("error", "pageerror"))
        failed = sum(
            1
            for n in session.network
            if n["status"] == "failed" or (isinstance(n["status"], int) and n["status"] >= 500)
        )
        header = [f"Page: {await page.title()}", f"URL: {page.url}"]
        if errors or failed or session.blocked:
            header.append(
                f"Signals: {errors} console error(s), {failed} failed/5xx request(s), "
                f"{len(session.blocked)} blocked request(s) - see browser_observations"
            )
        return redact("\n".join(header) + "\n\n" + _truncate(tree, MAX_SNAPSHOT), self.scope, self.env)


async def describe(locator: Locator) -> str:
    """Resilient locator code for a ref, e.g. get_by_role("button", name="Zapisz")."""
    try:
        normalized = str(await locator.normalize())
    except PlaywrightError:
        return ""
    return "" if normalized.startswith("<") else normalized


async def visible_text(locator: Locator) -> str:
    try:
        text = await locator.inner_text(timeout=2_000)
    except PlaywrightError:
        text = ""
    label = ""
    for attribute in ("aria-label", "value", "title"):
        try:
            label = await locator.get_attribute(attribute, timeout=1_000) or ""
        except PlaywrightError:
            label = ""
        if label:
            break
    return " ".join(f"{text} {label}".split())[:200]


class ActionLog:
    """Append-only JSONL log per session; action ids are cited as evidence."""

    def __init__(self, directory: Path, session: str) -> None:
        self.path = directory / f"{session}.jsonl"
        self.session = session

    def next_id(self) -> str:
        count = sum(1 for _ in self.path.open(encoding="utf-8")) if self.path.exists() else 0
        return f"a-{self.session}-{count + 1:03d}"

    def write(self, record: dict[str, Any]) -> str:
        action_id = self.next_id()
        entry = {"id": action_id, "time": datetime.now(UTC).isoformat(timespec="seconds"), **record}
        with self.path.open("a", encoding="utf-8") as out:
            out.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return action_id

    def tail(self, last: int) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines[-last:]]
