"""Hard cap on what one run spends on the LLM (QA_BUDGET_USD / `run --budget`).

Every session asks for a share before it starts and gets `max_budget_usd` = that share, so the
Agent SDK stops it when the share is used up. Shares are reserved: with N parallel sessions the
free budget is split between the sessions still able to start, and a session's unused share
returns to the pool when it ends. When the remaining budget is too small for a useful session,
later sessions are skipped (logged as `budget` in the report) and the deterministic phases
(suite run, report) still finish.

The SDK checks the budget between turns, so a session can overshoot its share by at most one
turn; everything else stays within the limit.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

MIN_SESSION_USD = 0.05
SKIPPED = "budget"


class Budget:
    def __init__(self, limit_usd: float | None = None, slots: int = 1) -> None:
        self.limit = limit_usd
        self.slots = max(1, slots)
        self.spent = 0.0
        self._reserved: dict[int, float] = {}
        self._next = 0

    def sync(self, sessions: Iterable[dict[str, Any]]) -> None:
        """Start from what earlier (checkpointed) sessions of this run already spent."""
        self.spent = sum(s.get("cost_usd", 0.0) for s in sessions)

    @property
    def remaining(self) -> float | None:
        return None if self.limit is None else max(0.0, self.limit - self.spent - sum(self._reserved.values()))

    def acquire(self) -> tuple[int, float | None] | None:
        """(token, share in USD or None when unlimited), or None when the budget is exhausted."""
        self._next += 1
        if self.limit is None:
            return self._next, None
        free = self.remaining or 0.0
        share = free / max(1, self.slots - len(self._reserved))
        if share < MIN_SESSION_USD:
            return None
        self._reserved[self._next] = share
        return self._next, share

    def release(self, token: int, cost_usd: float) -> None:
        self._reserved.pop(token, None)
        self.spent += cost_usd
