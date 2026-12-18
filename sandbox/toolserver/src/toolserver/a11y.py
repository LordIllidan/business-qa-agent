"""Accessibility checks with axe-core (vendored into the suite template at image build time).

The same axe.min.js serves the exploration tool (`browser_a11y`) and the suite's `axe` fixture,
so what the agent reports is what the regression test asserts.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

DEFAULT_TAGS = ("wcag2a", "wcag2aa", "wcag21a", "wcag21aa")
IMPACTS = ("minor", "moderate", "serious", "critical")
MAX_NODES = 3
MAX_HTML = 200
MAX_SUMMARY = 6_000

# Runs in the page after axe.min.js was evaluated; `selector` limits the check to a subtree.
RUN_JS = """async ([selector, tags]) => {
  const context = selector ? selector : document;
  const result = await axe.run(context, {runOnly: {type: "tag", values: tags}, resultTypes: ["violations"]});
  return result.violations.map(v => ({
    id: v.id, impact: v.impact, help: v.help, helpUrl: v.helpUrl, tags: v.tags,
    nodes: v.nodes.map(n => ({target: n.target, html: n.html, impact: n.impact})),
  }));
}"""


def axe_path(template: Path) -> Path:
    """axe.min.js: $QA_AXE_JS, else vendor/axe.min.js of the suite template."""
    override = os.environ.get("QA_AXE_JS")
    return Path(override) if override else template / "vendor" / "axe.min.js"


def impact_rank(impact: str | None) -> int:
    """0 (minor) .. 3 (critical); unknown or missing impact ranks lowest."""
    return IMPACTS.index(impact) if impact in IMPACTS else -1


def at_least(violations: list[dict[str, Any]], min_impact: str) -> list[dict[str, Any]]:
    if min_impact not in IMPACTS:
        raise ValueError(f"unknown impact {min_impact!r} (use {', '.join(IMPACTS)})")
    floor = impact_rank(min_impact)
    return [v for v in violations if impact_rank(v.get("impact")) >= floor]


def _target(node: dict[str, Any]) -> str:
    target = node.get("target") or []
    # Shadow DOM / iframe targets are nested lists.
    return " >> ".join(" ".join(t) if isinstance(t, list) else str(t) for t in target)


def summarize(violations: list[dict[str, Any]], url: str = "", limit: int = MAX_SUMMARY) -> str:
    """Compact text report, most severe first: rule, impact, help, node count, a few targets."""
    if not violations:
        return f"axe: no violations{' on ' + url if url else ''}"
    ordered = sorted(violations, key=lambda v: (-impact_rank(v.get("impact")), v.get("id", "")))
    total_nodes = sum(len(v.get("nodes") or []) for v in ordered)
    lines = [f"axe: {len(ordered)} violation(s), {total_nodes} element(s){' on ' + url if url else ''}"]
    for v in ordered:
        nodes = v.get("nodes") or []
        lines.append(f"- {v.get('id')} [{v.get('impact') or 'n/a'}] {v.get('help', '')} ({len(nodes)} element(s))")
        lines.append(f"  {v.get('helpUrl', '')}")
        for node in nodes[:MAX_NODES]:
            html = " ".join(str(node.get("html", "")).split())
            if len(html) > MAX_HTML:
                html = html[:MAX_HTML] + "..."
            lines.append(f"  * {_target(node)}: {html}")
        if len(nodes) > MAX_NODES:
            lines.append(f"  * ... {len(nodes) - MAX_NODES} more")
    text = "\n".join(lines)
    if len(text) > limit:
        text = text[:limit] + f"\n... [{len(text) - limit} chars truncated - use selector= to narrow the check]"
    return text
