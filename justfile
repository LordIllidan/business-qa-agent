set dotenv-load := false

# list recipes
default:
    @just --list

# create .env, .env.credentials, target.yaml and runs/ from the examples (does not overwrite)
init:
    python -c "import pathlib,secrets,shutil; e=pathlib.Path('.env'); e.exists() or e.write_text(pathlib.Path('.env.example').read_text().replace('SANDBOX_TOKEN=', 'SANDBOX_TOKEN=' + secrets.token_urlsafe(32), 1)); [pathlib.Path(d).exists() or shutil.copy(s, d) for s, d in (('.env.credentials.example', '.env.credentials'), ('target.example.yaml', 'target.yaml'))]; pathlib.Path('runs').mkdir(exist_ok=True)"
    @echo "Edit .env (auth), .env.credentials (test passwords) and target.yaml (application)."

# build the images
build:
    docker compose build sandbox
    docker compose --profile cli build agent
    docker compose --profile demo build demo-shop

# start the sandbox (re-run after changing target.yaml: the firewall is built at start)
up:
    docker compose up -d --force-recreate sandbox

# start the demo shop (http://localhost:8080) and its mailbox (http://localhost:8025), then the sandbox (so its firewall resolves them)
demo:
    docker compose --profile demo up -d --wait mailpit demo-shop
    docker compose up -d --force-recreate --wait sandbox

# restart the demo shop with another set of deliberate defects (demo/defects.yaml), e.g. just demo-variant D4,D5,D6 (D9,D10: accessibility, mobile)
demo-variant DEFECTS:
    DEMO_DEFECTS={{DEFECTS}} docker compose --profile demo up -d --force-recreate --wait mailpit demo-shop
    docker compose up -d --force-recreate --wait sandbox

# check sandbox, firewall and credentials from the agent container
check:
    docker compose run --rm agent check

# run the agent; extra args go to `qa-agent run`, e.g. just run --review-scope
run *ARGS:
    docker compose run --rm agent run {{ARGS}}

# continue a paused or interrupted run (applies runs/<id>/review.yaml first), e.g. just resume <id> --budget 15
resume RUN_ID *ARGS:
    docker compose run --rm agent resume {{RUN_ID}} {{ARGS}}

# re-render the documents from the last checkpoint
report RUN_ID:
    docker compose run --rm agent report {{RUN_ID}}

# re-run a run's regression suite (no LLM)
regress RUN_ID *ARGS:
    docker compose run --rm agent regress {{RUN_ID}} {{ARGS}}

# score a demo run against the planted defects (demo/defects.yaml), e.g. just eval <run-id> --active D4,D5,D6
eval RUN_ID *ARGS:
    docker compose run --rm -v ./demo/defects.yaml:/truth/defects.yaml:ro agent eval {{RUN_ID}} --truth /truth/defects.yaml {{ARGS}}

# Xray / TestRail / Jira import files of a finished run (runs/<id>/export), e.g. just export <id> --project SHOP
export RUN_ID *ARGS:
    docker compose run --rm agent export {{RUN_ID}} {{ARGS}}

# results of all runs and regress re-runs over time (runs/trend.md)
trend *ARGS:
    docker compose run --rm agent trend {{ARGS}}

# stop everything
down:
    docker compose --profile demo --profile cli down

# unit tests + lint for both Python packages (no Docker, no LLM)
test:
    cd sandbox/toolserver && uv run python -m pytest -q && uv run ruff check . && uv run ruff format --check .
    cd agent && uv run python -m pytest -q && uv run ruff check . && uv run ruff format --check .

# agent unit tests + lint in a Linux container (when Windows Smart App Control blocks DLLs in .venv)
test-docker:
    MSYS_NO_PATHCONV=1 docker run --rm -v ./:/r -v qa-uv-cache:/root/.cache -w /r/agent -e UV_PROJECT_ENVIRONMENT=/root/.cache/venv -e UV_LINK_MODE=copy -e PYTHONDONTWRITEBYTECODE=1 -e PIP_DISABLE_PIP_VERSION_CHECK=1 -e PIP_ROOT_USER_ACTION=ignore python:3.13-slim-trixie sh -c "pip install -q uv && uv sync --frozen -q && uv run --frozen python -m pytest -q -p no:cacheprovider && uv run --frozen ruff check . && uv run --frozen ruff format --check ."

# browser, guard and suite runner against the demo shop, inside the sandbox image (needs `just demo`)
test-integration:
    MSYS_NO_PATHCONV=1 docker compose run --rm --no-deps -v ./sandbox/toolserver/tests:/tests:ro -e PYTHONDONTWRITEBYTECODE=1 -e QA_CUSTOMER_PASSWORD=Klient123! -e QA_CUSTOMER2_PASSWORD=Klient456! -e QA_ADMIN_PASSWORD=Admin123! -e QA_RESET_TOKEN=demo-reset-token sandbox python -m pytest /tests/test_integration.py -p no:cacheprovider -W ignore::pytest.PytestUnknownMarkWarning -o addopts= -o asyncio_mode=auto -o asyncio_default_fixture_loop_scope=function -q
