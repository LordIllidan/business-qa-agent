#!/usr/bin/env bash
# Default-deny egress firewall. Reads allowed IPs/CIDRs (one per line) from stdin.
# Allows loopback (incl. Docker's embedded DNS at 127.0.0.11), replies to inbound
# connections, and the listed networks. Everything else is REJECTed so tools fail fast.
set -euo pipefail

mapfile -t allowed < <(grep -Ev '^\s*(#|$)' || true)

for cmd in iptables ip6tables; do
  "$cmd" -F OUTPUT
  "$cmd" -P OUTPUT ACCEPT
  "$cmd" -A OUTPUT -o lo -j ACCEPT
  "$cmd" -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
done

for net in "${allowed[@]}"; do
  if [[ "$net" == *:* ]]; then
    ip6tables -A OUTPUT -d "$net" -j ACCEPT
  else
    iptables -A OUTPUT -d "$net" -j ACCEPT
  fi
  echo "firewall: allow $net"
done

iptables -A OUTPUT -j REJECT --reject-with icmp-admin-prohibited
ip6tables -A OUTPUT -j REJECT --reject-with icmp6-adm-prohibited
iptables -P OUTPUT DROP
ip6tables -P OUTPUT DROP

# Self-check: something clearly outside the allowlist must be unreachable.
if curl -s --max-time 3 -o /dev/null https://1.1.1.1 2>/dev/null; then
  echo "firewall: self-check FAILED (1.1.1.1 reachable)" >&2
  exit 1
fi
echo "firewall: default-deny active (${#allowed[@]} allowed networks)"
