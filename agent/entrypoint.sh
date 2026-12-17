#!/usr/bin/env bash
# Install the agent's egress allowlist (Anthropic API + sandbox + EGRESS_ALLOW), then drop
# to the unprivileged `agent` user with an empty capability bounding set.
set -euo pipefail

# Empty values from compose would still count as "set" for Claude Code's auth precedence.
for var in ANTHROPIC_API_KEY CLAUDE_CODE_OAUTH_TOKEN QA_MODEL QA_EFFORT; do
  if [[ -z "${!var:-}" ]]; then unset "$var"; fi
done
if [[ -n "${ANTHROPIC_API_KEY:-}" && -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]]; then
  echo "entrypoint: both ANTHROPIC_API_KEY and CLAUDE_CODE_OAUTH_TOKEN set - the API key wins" >&2
fi

resolve() { getent ahostsv4 "$1" | awk '{print $1}' | sort -u; }

if [[ "${AGENT_FIREWALL:-1}" == "1" ]]; then
  sandbox_host="$(python3 -c 'import os,urllib.parse as u;print(u.urlsplit(os.environ.get("SANDBOX_URL","http://sandbox:8000/mcp")).hostname)')"
  {
    echo "160.79.104.0/23"           # Anthropic API (published range)
    resolve api.anthropic.com
    resolve "$sandbox_host"
    for domain in ${EGRESS_ALLOW:-}; do resolve "$domain"; done
  } | /usr/local/bin/egress-firewall.sh
else
  echo "entrypoint: WARNING firewall disabled (AGENT_FIREWALL=0)" >&2
fi

exec setpriv --reuid=agent --regid=agent --init-groups \
  --inh-caps=-all --bounding-set=-all --no-new-privs \
  env HOME=/home/agent USER=agent "$@"
