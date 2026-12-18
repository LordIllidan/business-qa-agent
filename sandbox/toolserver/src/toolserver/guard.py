"""Checks the tool server applies before it acts.

The egress firewall is the security boundary. These checks fail fast with a reason the model
can act on ("host X is out of scope", "this button is forbidden") and keep secrets out of
everything the model reads.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from .scope import IPNetwork, Scope

SECRET_RE = re.compile(r"\$\{secret:([A-Za-z0-9_.-]+)\}")
# Python files the agent may write into the suite: tests, conftest and helper modules.
SUITE_FILE_RE = re.compile(r"^[a-z0-9_]+\.py$")
INTERNAL_SCHEMES = {"about", "data", "blob"}


def check_url(url: str, scope: Scope, resolved: list[IPNetwork] | None = None) -> str | None:
    """Return a reason to block a request to `url`, or None when it may go out."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return f"blocked: unparsable url {url!r}"
    if parts.scheme in INTERNAL_SCHEMES:
        return None
    if parts.scheme not in {"http", "https", "ws", "wss"}:
        return f"blocked: scheme {parts.scheme!r} is not allowed"
    if not host:
        return f"blocked: url without host {url!r}"
    if not scope.allows_host(host, resolved):
        return f"blocked: {host!r} is out of scope (allowed: {sorted(scope.hostnames)})"
    excluded = scope.excluded_path(parts.path or "/")
    if excluded:
        return f"blocked: path {parts.path!r} is excluded by the target file ({excluded})"
    return None


def check_action(description: str, scope: Scope) -> str | None:
    """Return a reason when a click/submit matches one of the target's forbidden actions."""
    for pattern in scope.forbidden_actions:
        if pattern.search(description):
            return (
                f"blocked: {description!r} matches forbidden action {pattern.pattern!r}. "
                "Record it as not tested (record_coverage) instead of working around it."
            )
    return None


def expand_secrets(value: str, scope: Scope, env: dict[str, str] | None = None) -> str:
    """Replace ${secret:<account id or role>} with that account's password; ValueError when unknown."""

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        account = scope.account(key)
        if account is None:
            known = sorted({a.id for a in scope.accounts} | {a.role for a in scope.accounts})
            raise ValueError(f"unknown account role or id {key!r} (known: {known})")
        password = account.password(env)
        if not password:
            raise ValueError(f"no password for account {key!r}: set {account.password_env} in .env.credentials")
        return password

    return SECRET_RE.sub(replace, value)


def redact(text: str, scope: Scope, env: dict[str, str] | None = None) -> str:
    """Mask every account password (and the reset token) that appears in text the model will read."""
    for secret in secrets_of(scope, env):
        text = text.replace(secret, "***")
    return text


def secrets_of(scope: Scope, env: dict[str, str] | None = None) -> list[str]:
    """Configured secret values long enough to mask safely, longest first."""
    values = [a.password(env) for a in scope.accounts]
    if scope.reset:
        values.append(scope.reset.token(env))
    return sorted({v for v in values if v and len(v) >= 4}, key=len, reverse=True)


def suite_path(root: Path, relative: str) -> Path:
    """Resolve a file inside the suite's tests directory; raise ValueError for anything else."""
    rel = PurePosixPath(relative.replace("\\", "/"))
    if rel.is_absolute() or ".." in rel.parts or len(rel.parts) > 2:
        raise ValueError("path must be relative to tests/, e.g. test_cart.py or pages/cart.py")
    if not SUITE_FILE_RE.match(rel.name):
        raise ValueError("only lower_snake_case .py files are allowed")
    if len(rel.parts) == 2 and not SUITE_FILE_RE.match(rel.parts[0] + ".py"):
        raise ValueError("sub-directory names must be lower_snake_case")
    return root.joinpath(*rel.parts)
