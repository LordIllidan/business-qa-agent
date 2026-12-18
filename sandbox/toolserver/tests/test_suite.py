from pathlib import Path
from typing import Any

import pytest

from toolserver.scope import Scope
from toolserver.suite import Run, SuiteRunner, parse_junit, suite_env

TEMPLATE = Path(__file__).resolve().parents[2] / "suite-template"

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="3">
  <testcase classname="test_cart" name="test_add" file="tests/test_cart.py" time="1.20">
    <properties><property name="case" value="TC-cart-01"/></properties>
  </testcase>
  <testcase classname="test_cart" name="test_once" file="tests/test_cart.py" time="2.0">
    <properties><property name="case" value="TC-cart-02"/><property name="case" value="TC-cart-03"/></properties>
    <failure message="AssertionError: expected 45,00 zł">trace</failure>
  </testcase>
  <testcase classname="test_orders" name="test_skip" time="0">
    <skipped message="no admin password"/>
  </testcase>
</testsuite></testsuites>
"""


@pytest.fixture
def scope(tmp_path: Path) -> Scope:
    f = tmp_path / "target.yaml"
    f.write_text(
        "name: d\ntargets: [{url: 'http://shop:8080'}]\n"
        "accounts: [{role: shop-admin, username: a@x.test, password_env: PW}]\n",
        encoding="utf-8",
    )
    return Scope.load(f)


def test_parse_junit(tmp_path: Path) -> None:
    xml = tmp_path / "junit.xml"
    xml.write_text(JUNIT, encoding="utf-8")
    tests = parse_junit(xml)
    assert [(t["id"], t["outcome"]) for t in tests] == [
        ("tests/test_cart.py::test_add", "passed"),
        ("tests/test_cart.py::test_once", "failed"),
        ("test_orders.py::test_skip", "skipped"),
    ]
    assert tests[1]["cases"] == ["TC-cart-02", "TC-cart-03"]
    assert "45,00" in tests[1]["message"]
    assert parse_junit(tmp_path / "missing.xml") == []


def test_run_seeds_the_suite_without_overwriting(tmp_path: Path) -> None:
    run = Run.open(tmp_path, "r1", TEMPLATE)
    assert (run.suite / "conftest.py").exists() and (run.suite / "pytest.ini").exists()
    (run.suite / "conftest.py").write_text("# edited", encoding="utf-8")
    Run.open(tmp_path, "r1", TEMPLATE)
    assert (run.suite / "conftest.py").read_text(encoding="utf-8") == "# edited"
    with pytest.raises(ValueError):
        Run.open(tmp_path, "../escape", TEMPLATE)


def test_suite_env_passes_credentials_and_base_url(scope: Scope) -> None:
    env = suite_env(scope, {"PW": "secret!", "PATH": "/bin", "OPENAI_API_KEY": "nope"})
    assert env["BASE_URL"] == "http://shop:8080"
    assert env["QA_SHOP_ADMIN_USERNAME"] == "a@x.test" and env["QA_SHOP_ADMIN_PASSWORD"] == "secret!"
    assert "OPENAI_API_KEY" not in env and env["PATH"] == "/bin"


def test_suite_env_maps_roles_to_pool_accounts(tmp_path: Path) -> None:
    f = tmp_path / "pool.yaml"
    f.write_text(
        "name: d\ntargets: [{url: 'http://shop:8080'}]\nmailbox: {url: 'http://mailpit:8025'}\naccounts:\n"
        "  - {role: customer, username: anna@x.test, password_env: PW1}\n"
        "  - {role: customer, username: jan@x.test, password_env: PW2}\n"
        "  - {role: admin, username: admin@x.test, password_env: PW3}\n",
        encoding="utf-8",
    )
    pool = Scope.load(f)
    env = {"PW1": "one", "PW2": "two", "PW3": "three"}
    default = suite_env(pool, env)
    assert (default["QA_CUSTOMER_USERNAME"], default["QA_CUSTOMER_PASSWORD"]) == ("anna@x.test", "one")
    assert default["QA_MAILBOX_URL"] == "http://mailpit:8025"
    mapped = suite_env(pool, env, {"customer": "customer-2"})
    assert (mapped["QA_CUSTOMER_USERNAME"], mapped["QA_CUSTOMER_PASSWORD"]) == ("jan@x.test", "two")
    assert mapped["QA_ADMIN_USERNAME"] == "admin@x.test"
    with pytest.raises(ValueError, match="unknown account id"):
        suite_env(pool, env, {"customer": "nobody"})
    with pytest.raises(ValueError, match="has role"):
        suite_env(pool, env, {"customer": "admin"})


def test_baseline_seeds_an_empty_suite_only(tmp_path: Path) -> None:
    base = Run.open(tmp_path, "base", TEMPLATE)
    (base.tests / "test_cart.py").write_text("# baseline test", encoding="utf-8")
    (base.suite / "conftest.py").write_text("# baseline conftest", encoding="utf-8")
    run = Run.open(tmp_path, "next", TEMPLATE, baseline="base")
    assert run.seeded_from == "base" and run.downloads.is_dir()
    assert (run.tests / "test_cart.py").read_text(encoding="utf-8") == "# baseline test"
    assert (run.suite / "conftest.py").read_text(encoding="utf-8") == "# baseline conftest"
    (run.tests / "test_cart.py").write_text("# maintained", encoding="utf-8")
    again = Run.open(tmp_path, "next", TEMPLATE, baseline="base")
    assert again.seeded_from is None
    assert (run.tests / "test_cart.py").read_text(encoding="utf-8") == "# maintained"
    with pytest.raises(ValueError, match="no suite"):
        Run.open(tmp_path, "other", TEMPLATE, baseline="missing")
    with pytest.raises(ValueError, match="invalid baseline"):
        Run.open(tmp_path, "other", TEMPLATE, baseline="../base")


def test_targets_are_checked(tmp_path: Path, scope: Scope) -> None:
    run = Run.open(tmp_path, "r2", TEMPLATE)
    runner = SuiteRunner(scope, {})
    assert runner.resolve_targets(run, None) == ["tests"]
    (run.tests / "test_cart.py").write_text("", encoding="utf-8")
    assert runner.resolve_targets(run, ["tests/test_cart.py::test_add"]) == ["tests/test_cart.py::test_add"]
    with pytest.raises(ValueError, match="does not exist"):
        runner.resolve_targets(run, ["test_missing.py"])
    with pytest.raises(ValueError):
        runner.resolve_targets(run, ["../conftest.py"])


async def test_stability_classifies_tests(tmp_path: Path, scope: Scope, monkeypatch: pytest.MonkeyPatch) -> None:
    run = Run.open(tmp_path, "r3", TEMPLATE)
    runner = SuiteRunner(scope, {})
    rounds = iter([("passed", "failed", "failed"), ("passed", "passed", "failed")])

    async def fake_run(
        _run: Run, paths: Any = None, keyword: Any = None, label: str = "", accounts: Any = None
    ) -> dict[str, Any]:
        outcomes = next(rounds)
        tests = [{"id": f"t{i}", "outcome": o, "cases": [f"C{i}"], "message": ""} for i, o in enumerate(outcomes)]
        return {"exit_code": 1, "timed_out": False, "elapsed_s": 1.0, "results_dir": label, "tests": tests}

    monkeypatch.setattr(runner, "run", fake_run)
    result = await runner.stability(run, 2)
    assert {t["id"]: t["status"] for t in result["tests"]} == {"t0": "passing", "t1": "flaky", "t2": "failing"}
    assert result["repeat"] == 2 and len(result["executions"]) == 2
