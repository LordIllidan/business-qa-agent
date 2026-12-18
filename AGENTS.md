# business-qa-agent: agent guide

Autonomous QA agent for business testing of web applications: discovers the app in a real
browser, writes the test scope and test cases, generates a pytest-playwright regression suite and
reports verified defects. Two containers: `agent` (LangGraph + Claude Agent SDK, holds the LLM
credential) and `sandbox` (Chromium + MCP tool server + suite runner, egress limited to the target,
holds the test account passwords). See README.md (Polish) for architecture and usage.

## Layout

- `agent/src/qa_agent/`: `graph.py` (pipeline), `prompts.py`, `records.py` (in-process MCP tools
  per phase, validation), `session.py` (Claude Agent SDK options), `report.py` (deterministic
  documents), `cli.py`.
- `agent/workspace/.claude/skills/`: skills the agent loads (discovery, test design, suite
  conventions, defect reporting).
- `sandbox/toolserver/src/toolserver/`: `server.py` (MCP tools + REST for run activation and
  stability), `browser.py` (Playwright pool, aria refs, action log), `suite.py` (run directory,
  pytest runner, junit parsing), `guard.py`, `scope.py`.
- `sandbox/suite-template/`: skeleton of the generated suite (conftest fixtures `account`, `unique`).
- `demo/`: practice shop with deliberate defects. Do not fix them: the README and the integration
  tests rely on them.

## Commands

- `just test`: unit tests + ruff for `sandbox/toolserver` and `agent` (no Docker, no LLM).
- `just build`, `just demo`, `just check`, `just test-integration`: images, demo lab, connectivity
  check, real Chromium tests inside the sandbox image.
- On Windows run pytest as `uv run python -m pytest` (Smart App Control blocks a fresh `pytest.exe`).

## Rules

- Security boundaries are the iptables egress allowlists and container separation. The browser
  router and `guard.py` fail fast with reasons; never weaken the firewall to make something work.
- The LLM credential never reaches the sandbox; test account passwords never reach the agent
  container, prompts or tool results (placeholders `${secret:<role>}`, `redact`).
- The agent's Claude sessions get no Bash/Write/Web tools; all actions go through the sandbox MCP
  server. Keep `permission_mode="dontAsk"` with an explicit allowlist.
- Every LLM call goes through a Claude Agent SDK session; LangGraph nodes must not call model APIs.
  `stabilize` and `report` stay deterministic.
- Graph state holds plain dicts (`model_dump()`) so the SQLite checkpointer can serialize them.
- Prompts, code and agent docs in English; README and business documents (per `language` in
  target.yaml) in Polish by default. Keep files LF.
- Branch -> PR -> green CI -> human merge. Never push to `main`.
