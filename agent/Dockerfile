# syntax=docker/dockerfile:1.7
# Agent: LangGraph + Claude Agent SDK (bundles the Claude Code binary). Holds the LLM
# credential; has no browser or test tools and reaches only the Anthropic API and the sandbox.
# Build context is the repository root (see compose.yaml).
FROM python:3.13-slim-trixie

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
  && apt-get install -y --no-install-recommends ca-certificates curl iptables util-linux \
  && rm -rf /var/lib/apt/lists/*

ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY agent/pyproject.toml /src/agent/pyproject.toml
COPY agent/src /src/agent/src
RUN pip install /src/agent && rm -rf /src

# Same uid as pwuser in the sandbox: both write into runs/<run-id>/.
RUN useradd --create-home --uid 1001 --shell /bin/bash agent && mkdir -p /out && chown agent:agent /out
COPY --chown=agent:agent agent/workspace /app/workspace

COPY --chmod=0755 common/egress-firewall.sh /usr/local/bin/egress-firewall.sh
COPY --chmod=0755 agent/entrypoint.sh /usr/local/bin/entrypoint.sh

ENV QA_WORKSPACE=/app/workspace \
    OUT_DIR=/out \
    SOURCE_DIR=/source \
    DOCS_DIR=/docs \
    TARGET_FILE=/config/target.yaml \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    DISABLE_AUTOUPDATER=1
WORKDIR /app/workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh", "qa-agent"]
CMD ["--help"]
