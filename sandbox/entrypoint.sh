#!/usr/bin/env bash
# Runs as root with NET_ADMIN/SETUID/SETGID only long enough to install the egress
# firewall, then drops to the unprivileged `pwuser` with an empty capability bounding set,
# so nothing started afterwards (browser, generated tests) can change the rules.
set -euo pipefail

target_file="${TARGET_FILE:-/config/target.yaml}"
if [[ ! -f "$target_file" ]]; then
  echo "entrypoint: target file $target_file not found (mount it, see target.example.yaml)" >&2
  exit 1
fi

if [[ "${SANDBOX_FIREWALL:-1}" == "1" ]]; then
  /opt/toolserver/bin/python -m toolserver.scope --cidrs "$target_file" | /usr/local/bin/egress-firewall.sh
else
  echo "entrypoint: WARNING firewall disabled (SANDBOX_FIREWALL=0)" >&2
fi

exec setpriv --reuid=pwuser --regid=pwuser --init-groups \
  --inh-caps=-all --bounding-set=-all --no-new-privs \
  env HOME=/home/pwuser USER=pwuser "$@"
