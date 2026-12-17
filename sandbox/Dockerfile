# syntax=docker/dockerfile:1.7
# QA sandbox: Chromium (Playwright) + MCP tool server + the regression suite runtime.
# No LLM credentials live here. Build context is the repository root (see compose.yaml).
FROM mcr.microsoft.com/playwright/python:v1.66.0-noble

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
  && apt-get install -y --no-install-recommends ca-certificates curl iptables util-linux python3-venv \
  && rm -rf /var/lib/apt/lists/*

ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY sandbox/toolserver /opt/toolserver-src
RUN python3 -m venv /opt/toolserver \
  && /opt/toolserver/bin/pip install /opt/toolserver-src pytest-asyncio \
  && rm -rf /opt/toolserver-src

COPY sandbox/suite-template /opt/suite-template
RUN mkdir -p /out && chown pwuser:pwuser /out

COPY --chmod=0755 common/egress-firewall.sh /usr/local/bin/egress-firewall.sh
COPY --chmod=0755 sandbox/entrypoint.sh /usr/local/bin/entrypoint.sh

# The base image ships the browsers in /ms-playwright (PLAYWRIGHT_BROWSERS_PATH).
ENV PATH=/opt/toolserver/bin:$PATH \
    TARGET_FILE=/config/target.yaml \
    OUT_DIR=/out \
    SUITE_TEMPLATE=/opt/suite-template
WORKDIR /out
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=5 \
  CMD curl -fsS http://127.0.0.1:8000/healthz || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["toolserver"]
