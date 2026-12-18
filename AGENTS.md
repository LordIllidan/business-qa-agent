# business-qa-agent: agent guide

Autonomous QA agent for business testing of web applications: discovers the app in a real
browser, writes the test scope and test cases, generates a pytest-playwright regression suite and
reports verified defects. Two containers: `agent` (LangGraph + Claude Agent SDK, holds the LLM
credential) and `sandbox` (Chromium + MCP tool server + suite runner, egress limited to the target,
holds the test account passwords). See README.md (Polish) for architecture and usage.

## Layout

- `agent/src/qa_agent/`: `graph.py` (pipeline), `prompts.py`, `records.py` (in-process MCP tools
  per phase, validation), `trace.py` (latest records, active cases, requirement traceability),
  `session.py` (Claude Agent SDK options), `budget.py` (run cost cap, shares per session),
  `review.py` (operator `review.yaml` at the scope pause), `report.py` (deterministic documents),
  `eval.py` (score a run against known defects), `export.py` (Xray / TestRail / Jira files),
  `trend.py` (results over time), `cli.py`.
- `agent/workspace/.claude/skills/`: skills the agent loads (discovery, test design, suite
  conventions, defect reporting).
- `sandbox/toolserver/src/toolserver/`: `server.py` (MCP tools + REST: run activation with baseline
  seeding, stability, reset hook, lint), `browser.py` (Playwright pool, aria refs, action log),
  `suite.py` (run directory, pytest runner, junit parsing), `lint.py` (static check of generated
  tests), `mailbox.py` (Mailpit client), `a11y.py` (axe-core summary), `guard.py`, `scope.py` (target file, account pool).
- `sandbox/suite-template/`: skeleton of the generated suite (conftest fixtures `account`, `unique`,
  `cleanup`, `mailbox`, `axe`; axe-core is vendored by the image into `vendor/`).
- `demo/`: practice shop with deliberate defects toggled by `DEMO_DEFECTS` (D1-D3 on by default, D9 accessibility and D10 mobile among the optional ones) and
  their ground truth `demo/defects.yaml` for `qa-agent eval`. Do not fix the defects: the README,
  the integration tests and the evaluation rely on them. Keep `defects.yaml` outside `demo/docs`
  (the agent must never see it).

## Commands

- `just test`: unit tests + ruff for `sandbox/toolserver` and `agent` (no Docker, no LLM).
- `just build`, `just demo`, `just check`, `just test-integration`: images, demo lab, connectivity
  check, real Chromium tests inside the sandbox image.
- `just demo-variant D4,D5`, `just eval <run-id> [--active ...]`: another defect set; recall/precision
  of a finished run. Compare prompt or skill changes on the same variant.
- `just export <run-id>`, `just trend`: import files for test-management tools; results over time.
- On Windows run pytest as `uv run python -m pytest` (Smart App Control blocks a fresh `pytest.exe`);
  `just test-docker` runs the agent tests in a Linux container when it also blocks `.venv` DLLs.
- `examples/github-actions/qa-regression.yml`: the generated suite in the application's CI. Keep
  actions pinned to full commit SHAs and the file clean under `actionlint`.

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
  List fields are append-only (reducers); "current" views (latest feature per id, active cases,
  latest script per file) live in `trace.py`.
- The operator's `review.yaml` is applied with `aupdate_state(..., as_node="plan")` so the author
  fan-out is recomputed from the reviewed scope; `reviewed` on a case is set only by the operator
  (the record tool strips it). Operator answers override the agent's assumptions in prompts.
- Every session goes through `run_session` in `graph.py`, which takes a share from `Budget`; do not
  start Agent SDK sessions elsewhere or the cost cap stops being hard.
- Export never sends data: tracker credentials and egress to trackers stay out of the containers.
- Every test case and defect states its oracle (`requirement` with refs, `observed`, `inferred`);
  test cases may only cite recorded requirement ids. Keep these checks in `records.py`.
- Prompts, code and agent docs in English; README and business documents (per `language` in
  target.yaml) in Polish by default. Keep files LF.
- Branch -> PR -> green CI -> human merge. Never push to `main`.
