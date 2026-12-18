"""One autonomous Claude Agent SDK session = one LangGraph node execution."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    HookMatcher,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolUseBlock,
    query,
)

from .config import Settings
from .records import Collector, build_records_server
from .state import SessionLog

log = logging.getLogger("qa_agent")

FILE_TOOLS = ["Read", "Grep", "Glob"]


@dataclass
class SessionSpec:
    phase: str
    label: str
    system_prompt: str
    prompt: str
    max_turns: int
    budget_usd: float | None = None


SessionRunner = Callable[[SessionSpec, Collector], Awaitable[SessionLog]]


def _path_guard(allowed_roots: list[Path]) -> Callable[..., Awaitable[dict[str, Any]]]:
    """PreToolUse hook: file tools may only touch the mounted documents, source and the workspace.
    Keeps the model away from /proc/*/environ (credentials) and the rest of the container."""
    roots = [r.resolve() for r in allowed_roots]

    async def hook(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        tool_input = input_data.get("tool_input", {})
        raw = tool_input.get("file_path") or tool_input.get("path")
        if not raw:
            return {}
        path = Path(raw).resolve()
        if any(path == r or path.is_relative_to(r) for r in roots):
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": f"{path} is outside the allowed roots {[str(r) for r in roots]}",
            }
        }

    return hook


def build_options(settings: Settings, spec: SessionSpec, collector: Collector) -> ClaudeAgentOptions:
    references = [p for p in (settings.docs_dir, settings.source_dir) if p]
    file_tools = FILE_TOOLS if references else []
    return ClaudeAgentOptions(
        system_prompt=spec.system_prompt,
        # Built-in tools: only read-only file access to the mounted documents/source (no Bash,
        # no web) - everything that touches the application happens in the sandbox through MCP.
        tools=file_tools + ["Skill"],
        allowed_tools=file_tools + ["mcp__sandbox", "mcp__qa"],
        disallowed_tools=["Bash", "Write", "Edit", "WebFetch", "WebSearch", "Task"],
        permission_mode="dontAsk",
        mcp_servers={
            "sandbox": {
                "type": "http",
                "url": settings.sandbox_url,
                "headers": {"Authorization": f"Bearer {settings.sandbox_token}"},
            },
            "qa": build_records_server(collector),
        },
        strict_mcp_config=True,
        setting_sources=["project"],
        skills="all",
        cwd=str(settings.workspace),
        max_turns=spec.max_turns,
        max_budget_usd=spec.budget_usd,
        model=settings.model,
        effort=settings.effort,
        hooks={
            "PreToolUse": [
                HookMatcher(matcher="Read|Grep|Glob", hooks=[_path_guard([settings.workspace, *references])])
            ]
        },
        env={"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"},
    )


def _summarize_tool_use(block: ToolUseBlock) -> str:
    args = json.dumps(block.input, ensure_ascii=False)
    return f"{block.name} {args[:160]}{'...' if len(args) > 160 else ''}"


def make_claude_runner(settings: Settings, transcript_dir: Path) -> SessionRunner:
    async def run(spec: SessionSpec, collector: Collector) -> SessionLog:
        transcript_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        transcript = transcript_dir / f"{stamp}-{spec.label}.jsonl"
        result = SessionLog(phase=spec.phase, label=spec.label)
        log.info("[%s] session start", spec.label)
        with transcript.open("w", encoding="utf-8") as out:
            async for message in query(prompt=spec.prompt, options=build_options(settings, spec, collector)):
                out.write(json.dumps(_to_jsonable(message), ensure_ascii=False, default=str) + "\n")
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, ToolUseBlock):
                            log.info("[%s] -> %s", spec.label, _summarize_tool_use(block))
                        elif isinstance(block, TextBlock) and block.text.strip():
                            log.debug("[%s] %s", spec.label, block.text.strip()[:300])
                elif isinstance(message, SystemMessage) and message.subtype == "init":
                    servers = message.data.get("mcp_servers", [])
                    failed = [s for s in servers if s.get("status") not in ("connected", None)]
                    if failed:
                        log.warning("[%s] MCP servers not connected: %s", spec.label, failed)
                elif isinstance(message, ResultMessage):
                    result.turns = message.num_turns
                    result.cost_usd = message.total_cost_usd or 0.0
                    result.is_error = message.is_error
                    result.stop_reason = message.stop_reason or message.subtype
                    result.result = (message.result or "")[:4000]
        log.info(
            "[%s] session end: turns=%s cost=$%.2f error=%s (%s)",
            spec.label,
            result.turns,
            result.cost_usd,
            result.is_error,
            result.stop_reason,
        )
        return result

    return run


def _to_jsonable(message: Any) -> dict[str, Any]:
    if hasattr(message, "__dataclass_fields__"):
        from dataclasses import asdict

        try:
            return {"type": type(message).__name__, **asdict(message)}
        except TypeError:
            pass
    return {"type": type(message).__name__, "repr": repr(message)}
