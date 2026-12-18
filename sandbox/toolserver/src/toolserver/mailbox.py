"""Test mailbox (Mailpit HTTP API): lets the agent check e-mails the application sends.

Configured in target.yaml as `mailbox: {url: http://mailpit:8025}`; its host joins the scope,
so the firewall allows it. Only reads: listing and reading messages.
"""

from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request
from typing import Any

MAX_TEXT = 6_000


def _address(entry: dict[str, Any] | None) -> str:
    if not entry:
        return ""
    name, address = entry.get("Name") or "", entry.get("Address") or ""
    return f"{name} <{address}>" if name else address


def _summary(message: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": message.get("ID", ""),
        "from": _address(message.get("From")),
        "to": [_address(t) for t in message.get("To") or []],
        "subject": message.get("Subject", ""),
        "created": message.get("Created") or message.get("Date") or "",
        "snippet": message.get("Snippet", ""),
    }


class Mailbox:
    def __init__(self, base_url: str, timeout_s: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    def _get(self, path: str) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        if not url.startswith(("http://", "https://")):
            raise ValueError(f"mailbox url must be http(s): {url!r}")
        with urllib.request.urlopen(url, timeout=self.timeout_s) as response:  # noqa: S310 - scheme checked
            return json.loads(response.read().decode("utf-8"))

    async def list(self, to: str | None = None, last: int = 10) -> list[dict[str, Any]]:
        last = max(1, min(last, 50))
        if to:
            path = f"/api/v1/search?limit={last}&query=" + urllib.parse.quote(f"to:{to}")
        else:
            path = f"/api/v1/messages?limit={last}"
        data = await asyncio.to_thread(self._get, path)
        return [_summary(m) for m in data.get("messages") or []]

    async def read(self, message_id: str) -> dict[str, Any]:
        if not message_id or not all(ch.isalnum() or ch in "-_" for ch in message_id):
            raise ValueError(f"invalid message id {message_id!r}")
        data = await asyncio.to_thread(self._get, f"/api/v1/message/{message_id}")
        text = data.get("Text") or ""
        return {
            **_summary(data),
            "text": text[:MAX_TEXT] + ("\n... [truncated]" if len(text) > MAX_TEXT else ""),
            "html_length": len(data.get("HTML") or ""),
            "attachments": [a.get("FileName", "") for a in data.get("Attachments") or []],
        }
