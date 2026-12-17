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


@dataclass(frozen=True)
class Account:
    role: str
    username: str
    password_env: str | None = None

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
        scope.accounts = [
            Account(role=str(a["role"]), username=str(a["username"]), password_env=a.get("password_env"))
            for a in data.get("accounts") or []
        ]
        scope.actions_per_minute = int((data.get("limits") or {}).get("actions_per_minute", 120))
        return scope

    def _add(self, entry: str) -> None:
        entry = entry.strip().lower()
        try:
            self.networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            self.hostnames.add(entry.rstrip("."))

    def account(self, role: str) -> Account | None:
        return next((a for a in self.accounts if a.role == role), None)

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


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "--cidrs":
        print("usage: python -m toolserver.scope --cidrs TARGET_FILE", file=sys.stderr)
        return 2
    for net in Scope.load(argv[1]).resolve():
        print(net)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
