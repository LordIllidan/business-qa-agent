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

# start the demo shop (http://localhost:8080), then the sandbox (so its firewall resolves it)
demo:
    docker compose --profile demo up -d --wait demo-shop
    docker compose up -d --force-recreate --wait sandbox

# check sandbox, firewall and credentials from the agent container
check:
    docker compose run --rm agent check

# run the agent; extra args go to `qa-agent run`, e.g. just run --review-scope
run *ARGS:
    docker compose run --rm agent run {{ARGS}}

# continue a paused or interrupted run
resume RUN_ID:
    docker compose run --rm agent resume {{RUN_ID}}

# re-render the documents from the last checkpoint
report RUN_ID:
    docker compose run --rm agent report {{RUN_ID}}

# re-run a run's regression suite (no LLM)
regress RUN_ID *ARGS:
    docker compose run --rm agent regress {{RUN_ID}} {{ARGS}}

# stop everything
down:
    docker compose --profile demo --profile cli down

# unit tests + lint for both Python packages (no Docker, no LLM)
test:
    cd sandbox/toolserver && uv run python -m pytest -q && uv run ruff check . && uv run ruff format --check .
    cd agent && uv run python -m pytest -q && uv run ruff check . && uv run ruff format --check .

# browser, guard and suite runner against the demo shop, inside the sandbox image (needs `just demo`)
test-integration:
    docker compose run --rm --no-deps -v ./sandbox/toolserver/tests:/tests:ro -e PYTHONDONTWRITEBYTECODE=1 -e QA_CUSTOMER_PASSWORD=Klient123! -e QA_ADMIN_PASSWORD=Admin123! sandbox python -m pytest /tests/test_integration.py -p no:cacheprovider -W ignore::pytest.PytestUnknownMarkWarning -o addopts= -o asyncio_mode=auto -o asyncio_default_fixture_loop_scope=function -q
