"""REST side of the sandbox: the deterministic steps of the pipeline (no LLM involved)."""

from __future__ import annotations

from typing import Any, Protocol

import httpx


class SandboxApi(Protocol):
    async def activate(self, run_id: str) -> dict[str, Any]: ...

    async def stability(self, repeat: int) -> dict[str, Any]: ...


class HttpSandboxApi:
    def __init__(self, base_url: str, token: str, timeout_s: float = 3_600) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"}
        self.timeout_s = timeout_s

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            response = await client.post(f"{self.base_url}{path}", json=payload, headers=self.headers)
            response.raise_for_status()
            return response.json()

    async def activate(self, run_id: str) -> dict[str, Any]:
        return await self._post("/api/run", {"run_id": run_id})

    async def stability(self, repeat: int) -> dict[str, Any]:
        return await self._post("/api/suite", {"repeat": repeat})
