"""Target file (agent side, without passwords) and runtime settings."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

LANGUAGES = {"pl": "Polish", "en": "English"}


class Target(BaseModel):
    url: str
    notes: str = ""


class Account(BaseModel):
    role: str
    username: str
    # The password stays in the sandbox (.env.credentials); the agent only knows its placeholder.
    password_env: str | None = None
    notes: str = ""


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
    limits: Limits = Field(default_factory=Limits)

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
                lines.append(f"- role={a.role} username={a.username} password=${{secret:{a.role}}} {a.notes}".rstrip())
        else:
            lines += ["", "No test accounts: test what is reachable without logging in."]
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
    max_turns: dict[str, int] = Field(
        default_factory=lambda: {"discover": 80, "explore": 60, "plan": 40, "author": 100, "verify": 40}
    )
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
            "repeat": int(os.environ.get("QA_REPEAT", "2")),
            "workspace": Path(os.environ.get("QA_WORKSPACE", "/app/workspace")),
        }
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls.model_validate(values)
