"""Target file: which application may be tested and how (sandbox side).

The same file (target.yaml) drives four layers:
  1. egress-firewall.sh (via `python -m toolserver.scope --cidrs`) - kernel-level egress allowlist,
  2. guard.py - explainable rejection of out-of-scope navigation and forbidden UI actions,
  3. the browser's request router (every page request is checked, not only navigations),
  4. the agent prompt (the agent container has its own loader, without passwords).
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import yaml

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
BROWSERS = ("chromium", "firefox", "webkit")


@dataclass(frozen=True)
class ResetHook:
    """HTTP request that brings the application back to a known state (operator-configured)."""

    url: str
    method: str = "POST"
    token_env: str | None = None

    def token(self, env: dict[str, str] | None = None) -> str | None:
        source = os.environ if env is None else env
        return source.get(self.token_env) if self.token_env else None


@dataclass(frozen=True)
class Account:
    role: str
    username: str
    password_env: str | None = None
    # Unique handle of this account (pools: several accounts per role). Defaults to the role for
    # the first account of a role and `<role>-<n>` for the n-th one.
    id: str = ""

    @property
    def env_key(self) -> str:
        """QA_<ROLE> prefix of the variables the generated tests read."""
        return "QA_" + re.sub(r"[^A-Za-z0-9]", "_", self.role).upper()

    def password(self, env: dict[str, str] | None = None) -> str | None:
        source = os.environ if env is None else env
        return source.get(self.password_env) if self.password_env else None


@dataclass
class Scope:
    name: str
    base_url: str = ""
    hostnames: set[str] = field(default_factory=set)
    networks: list[IPNetwork] = field(default_factory=list)
    exclude_paths: list[str] = field(default_factory=list)
    forbidden_actions: list[re.Pattern[str]] = field(default_factory=list)
    accounts: list[Account] = field(default_factory=list)
    actions_per_minute: int = 120
    reset: ResetHook | None = None
    mailbox_url: str | None = None
    # Browsers the regression suite runs in, and an optional Playwright device name for one extra
    # mobile pass (chromium with the device's viewport, user agent and touch).
    browsers: list[str] = field(default_factory=lambda: ["chromium"])
    mobile_device: str | None = None

    @classmethod
    def load(cls, path: str | Path) -> Scope:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        targets = data.get("targets") or []
        if not targets:
            raise ValueError("target file needs at least one entry in `targets`")
        scope = cls(name=str(data.get("name", "unnamed")), base_url=str(targets[0]["url"]).rstrip("/"))
        for target in targets:
            host = urlsplit(target["url"]).hostname
            if not host:
                raise ValueError(f"target url without host: {target['url']!r}")
            scope._add(host)
        for entry in data.get("hosts") or []:
            scope._add(str(entry))
        scope.exclude_paths = [str(p) for p in data.get("exclude_paths") or []]
        scope.forbidden_actions = [re.compile(str(p)) for p in data.get("forbidden_actions") or []]
        scope.accounts = _accounts(data.get("accounts") or [])
        scope.actions_per_minute = int((data.get("limits") or {}).get("actions_per_minute", 120))
        reset = data.get("reset")
        if reset:
            url = str(reset["url"])
            scope.reset = ResetHook(
                url=scope.base_url + url if url.startswith("/") else url,
                method=str(reset.get("method", "POST")).upper(),
                token_env=reset.get("token_env"),
            )
        mailbox = data.get("mailbox")
        if mailbox:
            scope.mailbox_url = str(mailbox["url"]).rstrip("/")
            host = urlsplit(scope.mailbox_url).hostname
            if not host:
                raise ValueError(f"mailbox url without host: {scope.mailbox_url!r}")
            scope._add(host)
        scope.browsers = parse_browsers(data.get("browsers"))
        device = data.get("mobile_device")
        scope.mobile_device = (str(device).strip() or None) if device else None
        return scope

    def _add(self, entry: str) -> None:
        entry = entry.strip().lower()
        try:
            self.networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            self.hostnames.add(entry.rstrip("."))

    def account(self, key: str) -> Account | None:
        """Account by id, or the first account of a role."""
        return next((a for a in self.accounts if a.id == key), None) or next(
            (a for a in self.accounts if a.role == key), None
        )

    def resolve(self) -> list[IPNetwork]:
        """Literal networks plus every address the scoped hostnames resolve to right now."""
        nets = list(self.networks)
        for host in sorted(self.hostnames):
            try:
                infos = socket.getaddrinfo(host, None)
            except socket.gaierror:
                print(f"scope: cannot resolve {host!r}, skipping", file=sys.stderr)
                continue
            for info in infos:
                net = ipaddress.ip_network(info[4][0])
                if net not in nets:
                    nets.append(net)
        return nets

    def allows_host(self, host: str, resolved: list[IPNetwork] | None = None) -> bool:
        host = host.strip().strip("[]").lower().rstrip(".")
        if not host:
            return False
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            return host in self.hostnames or host == "localhost"
        if addr.is_loopback:
            return True
        return any(addr in net for net in (resolved if resolved is not None else self.networks))

    def excluded_path(self, path: str) -> str | None:
        return next((prefix for prefix in self.exclude_paths if path.startswith(prefix)), None)


def parse_browsers(value: object) -> list[str]:
    """`browsers` of target.yaml: a list (or one name) of chromium/firefox/webkit, default chromium."""
    if value is None or value == []:
        return ["chromium"]
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, list):
        raise ValueError(f"`browsers` must be a list, got {value!r}")
    out: list[str] = []
    for name in names:
        browser = str(name).strip().lower()
        if browser not in BROWSERS:
            raise ValueError(f"unknown browser {name!r} (use {', '.join(BROWSERS)})")
        if browser not in out:
            out.append(browser)
    return out


def _accounts(entries: list[dict]) -> list[Account]:
    accounts: list[Account] = []
    per_role: dict[str, int] = {}
    for entry in entries:
        role = str(entry["role"])
        per_role[role] = per_role.get(role, 0) + 1
        default = role if per_role[role] == 1 else f"{role}-{per_role[role]}"
        account_id = str(entry.get("id") or default)
        if not ACCOUNT_ID_RE.match(account_id):
            raise ValueError(f"invalid account id {account_id!r}")
        if any(a.id == account_id for a in accounts):
            raise ValueError(f"duplicate account id {account_id!r}")
        accounts.append(
            Account(role=role, username=str(entry["username"]), password_env=entry.get("password_env"), id=account_id)
        )
    return accounts


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "--cidrs":
        print("usage: python -m toolserver.scope --cidrs TARGET_FILE", file=sys.stderr)
        return 2
    for net in Scope.load(argv[1]).resolve():
        print(net)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
