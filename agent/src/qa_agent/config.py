"""Target file (agent side, without passwords) and runtime settings."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

LANGUAGES = {"pl": "Polish", "en": "English"}


class Target(BaseModel):
    url: str
    notes: str = ""


class Account(BaseModel):
    role: str
    username: str
    # Several accounts per role form a pool: parallel sessions get different accounts, so their
    # server-side state (carts, drafts) does not collide. Default id: the role for the first
    # account of a role, <role>-<n> for the n-th (the sandbox derives the same ids).
    id: str = ""
    # The password stays in the sandbox (.env.credentials); the agent only knows its placeholder.
    password_env: str | None = None
    notes: str = ""


class Mailbox(BaseModel):
    url: str


class Limits(BaseModel):
    actions_per_minute: int = 120


class Engagement(BaseModel):
    name: str
    language: Literal["pl", "en"] = "pl"
    targets: list[Target]
    hosts: list[str] = Field(default_factory=list)
    exclude_paths: list[str] = Field(default_factory=list)
    forbidden_actions: list[str] = Field(default_factory=list)
    accounts: list[Account] = Field(default_factory=list)
    focus: str = ""
    rules: str = ""
    mailbox: Mailbox | None = None
    reset: dict | None = None
    # The suite runs in every listed browser; mobile_device adds a Chromium pass emulating that
    # Playwright device (the sandbox reads the same keys).
    browsers: list[Literal["chromium", "firefox", "webkit"]] = Field(default_factory=lambda: ["chromium"])
    mobile_device: str | None = None
    limits: Limits = Field(default_factory=Limits)

    @model_validator(mode="after")
    def _account_ids(self) -> Engagement:
        seen: dict[str, int] = {}
        for account in self.accounts:
            seen[account.role] = seen.get(account.role, 0) + 1
            if not account.id:
                n = seen[account.role]
                account.id = account.role if n == 1 else f"{account.role}-{n}"
        ids = [a.id for a in self.accounts]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate account ids: {duplicates}")
        return self

    def pool(self) -> dict[str, list[Account]]:
        """role -> accounts of that role, in file order."""
        roles: dict[str, list[Account]] = {}
        for account in self.accounts:
            roles.setdefault(account.role, []).append(account)
        return roles

    def lane(self, index: int) -> dict[str, Account]:
        """The accounts a parallel session uses: the index-th account of each role (round robin)."""
        return {role: accounts[index % len(accounts)] for role, accounts in self.pool().items()}

    def lane_prompt(self, index: int) -> str:
        lane = self.lane(index)
        if not lane:
            return "No test accounts."
        lines = ["Accounts for THIS session (other sessions may use the other accounts at the same time):"]
        lines += [
            f"- role {role}: account id {a.id}, username {a.username}, password ${{secret:{a.id}}}"
            for role, a in lane.items()
        ]
        mapping = ", ".join(f'"{role}": "{a.id}"' for role, a in lane.items())
        lines.append(f"Run suite tests with these accounts: run_tests(..., accounts={{{mapping}}}).")
        return "\n".join(lines)

    def max_parallel_lanes(self) -> int:
        """How many sessions can run in parallel without sharing an account."""
        sizes = [len(accounts) for accounts in self.pool().values()]
        return min(sizes) if sizes else 1_000

    @classmethod
    def load(cls, path: str | Path) -> Engagement:
        return cls.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))

    @property
    def base_url(self) -> str:
        return self.targets[0].url.rstrip("/")

    @property
    def language_name(self) -> str:
        return LANGUAGES[self.language]

    def to_prompt(self) -> str:
        lines = [f"Application: {self.name}", f"Base URL: {self.base_url}", "", "Targets:"]
        lines += [f"- {t.url}" + (f" ({t.notes})" if t.notes else "") for t in self.targets]
        if self.exclude_paths:
            lines.append("Excluded paths (never open): " + ", ".join(self.exclude_paths))
        if self.forbidden_actions:
            lines.append("Forbidden actions (the sandbox blocks clicks matching): " + ", ".join(self.forbidden_actions))
        if self.accounts:
            lines += ["", "Test accounts (type the password placeholder, the sandbox substitutes it):"]
            for a in self.accounts:
                lines.append(
                    f"- id={a.id} role={a.role} username={a.username} password=${{secret:{a.id}}} {a.notes}".rstrip()
                )
        else:
            lines += ["", "No test accounts: test what is reachable without logging in."]
        if self.mailbox:
            lines += [
                "",
                "E-mails the application sends land in a test mailbox: read them with mail_list / mail_read;",
                "tests use the `mailbox` fixture.",
            ]
        variants = ", ".join(self.browsers) + (f", mobile: {self.mobile_device}" if self.mobile_device else "")
        lines += ["", f"The regression suite runs in: {variants}."]
        if self.mobile_device:
            lines.append(
                f"Mobile users matter: check the main paths with browser_device(device={self.mobile_device!r})."
            )
        if self.reset:
            lines += ["", "The environment is reset to its seed data before the run and before the final suite run."]
        if self.focus:
            lines += ["", "Operator's focus for this run:", self.focus.strip()]
        if self.rules:
            lines += ["", "Operator rules:", self.rules.strip()]
        return "\n".join(lines)


def _mounted(path: Path) -> Path | None:
    return path if path.is_dir() and any(p.name != ".gitkeep" for p in path.iterdir()) else None


class Settings(BaseModel):
    sandbox_url: str = "http://sandbox:8000/mcp"
    sandbox_token: str = ""
    out_dir: Path = Path("/out")
    docs_dir: Path | None = None
    source_dir: Path | None = None
    model: str | None = None
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    concurrency: int = 1
    max_features: int = 8
    repeat: int = 2
    budget_usd: float | None = None
    max_turns: dict[str, int] = Field(
        default_factory=lambda: {
            "discover": 80,
            "explore": 60,
            "journeys": 60,
            "plan": 40,
            "author": 100,
            "fix": 40,
            "maintain": 60,
            "verify": 40,
        }
    )
    max_journeys: int = 4
    workspace: Path = Path("/app/workspace")

    @property
    def sandbox_base(self) -> str:
        return self.sandbox_url.rsplit("/mcp", 1)[0]

    @classmethod
    def from_env(cls, **overrides: object) -> Settings:
        values: dict[str, object] = {
            "sandbox_url": os.environ.get("SANDBOX_URL", "http://sandbox:8000/mcp"),
            "sandbox_token": os.environ.get("SANDBOX_TOKEN", ""),
            "out_dir": Path(os.environ.get("OUT_DIR", "/out")),
            "docs_dir": _mounted(Path(os.environ.get("DOCS_DIR", "/docs"))),
            "source_dir": _mounted(Path(os.environ.get("SOURCE_DIR", "/source"))),
            "model": os.environ.get("QA_MODEL") or None,
            "effort": os.environ.get("QA_EFFORT") or None,
            "concurrency": int(os.environ.get("QA_CONCURRENCY", "1")),
            "max_features": int(os.environ.get("QA_MAX_FEATURES", "8")),
            "max_journeys": int(os.environ.get("QA_MAX_JOURNEYS", "4")),
            "repeat": int(os.environ.get("QA_REPEAT", "2")),
            "budget_usd": float(os.environ["QA_BUDGET_USD"]) if os.environ.get("QA_BUDGET_USD") else None,
            "workspace": Path(os.environ.get("QA_WORKSPACE", "/app/workspace")),
        }
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls.model_validate(values)
