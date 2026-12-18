"""Shared fixtures of the generated regression suite.

Run it against any environment:
    pip install -r requirements.txt && playwright install chromium
    QA_CUSTOMER_USERNAME=... QA_CUSTOMER_PASSWORD=... pytest --base-url https://staging.example.test
    QA_MAILBOX_URL=http://localhost:8025   # optional: Mailpit API for e-mail checks (`mailbox`)
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any

import pytest


@pytest.fixture
def account() -> Callable[[str], tuple[str, str]]:
    """account("customer") -> (username, password) from QA_<ROLE>_USERNAME / QA_<ROLE>_PASSWORD."""

    def get(role: str) -> tuple[str, str]:
        key = "QA_" + re.sub(r"[^A-Za-z0-9]", "_", role).upper()
        username, password = os.environ.get(f"{key}_USERNAME"), os.environ.get(f"{key}_PASSWORD")
        if not username or not password:
            pytest.skip(f"set {key}_USERNAME and {key}_PASSWORD to run tests for role {role!r}")
        return username, password

    return get


@pytest.fixture
def unique() -> Callable[[str], str]:
    """unique("order") -> "order-<random>": test data that never collides with earlier runs."""

    def make(prefix: str) -> str:
        return f"{prefix}-{os.urandom(3).hex()}"

    return make


@pytest.fixture(autouse=True)
def _case_ids(request: pytest.FixtureRequest, record_property: Callable[[str, object], None]) -> None:
    for marker in request.node.iter_markers("case"):
        for case_id in marker.args:
            record_property("case", case_id)


@pytest.fixture
def cleanup() -> Iterator[Callable[..., None]]:
    """cleanup(fn, *args): undo what the test created; runs in reverse order even when the test fails."""
    actions: list[tuple[Callable[..., Any], tuple[Any, ...]]] = []

    def register(fn: Callable[..., Any], *args: Any) -> None:
        actions.append((fn, args))

    yield register
    errors = []
    for fn, args in reversed(actions):
        try:
            fn(*args)
        except Exception as exc:  # noqa: BLE001 - every cleanup runs, failures are reported together
            errors.append(f"{getattr(fn, '__name__', fn)}: {exc!r}")
    if errors:
        raise AssertionError("cleanup failed: " + "; ".join(errors))


class Mailbox:
    """Read-only client of the test mailbox (Mailpit HTTP API)."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def _get(self, path: str) -> dict[str, Any]:
        with urllib.request.urlopen(self.base_url + path, timeout=10) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8"))

    def messages(self, to: str | None = None) -> list[dict[str, Any]]:
        """Latest messages (newest first), optionally only those sent to `to`."""
        if to:
            data = self._get("/api/v1/search?limit=50&query=" + urllib.parse.quote(f"to:{to}"))
        else:
            data = self._get("/api/v1/messages?limit=50")
        return data.get("messages") or []

    def wait_for(self, to: str | None = None, subject: str | None = None, timeout: float = 15.0) -> dict[str, Any]:
        """First message matching `to` and the `subject` regex: {id, subject, to, from_, text, html}."""
        deadline = time.monotonic() + timeout
        pattern = re.compile(subject) if subject else None
        while True:
            for summary in self.messages(to):
                if pattern is None or pattern.search(summary.get("Subject", "")):
                    full = self._get(f"/api/v1/message/{summary['ID']}")
                    return {
                        "id": full["ID"],
                        "subject": full.get("Subject", ""),
                        "to": [t.get("Address", "") for t in full.get("To") or []],
                        "from_": (full.get("From") or {}).get("Address", ""),
                        "text": full.get("Text", ""),
                        "html": full.get("HTML", ""),
                    }
            if time.monotonic() > deadline:
                raise AssertionError(f"no e-mail to={to!r} subject~{subject!r} within {timeout}s")
            time.sleep(0.5)


@pytest.fixture
def mailbox() -> Mailbox:
    """The test mailbox; tests that use it are skipped when QA_MAILBOX_URL is not set."""
    url = os.environ.get("QA_MAILBOX_URL")
    if not url:
        pytest.skip("set QA_MAILBOX_URL (Mailpit API) to run e-mail checks")
    return Mailbox(url)
