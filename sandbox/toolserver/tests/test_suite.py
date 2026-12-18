from pathlib import Path
from typing import Any

import pytest

from toolserver.scope import Scope
from toolserver.suite import Run, SuiteRunner, ini_addopts, mobile_name, parse_junit, suite_env, variant_of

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


JUNIT_BROWSERS = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="3">
  <testcase classname="test_cart" name="test_add[chromium]" file="tests/test_cart.py" time="1"/>
  <testcase classname="test_cart" name="test_add[firefox]" file="tests/test_cart.py" time="1"/>
  <testcase classname="test_api" name="test_health" file="tests/test_api.py" time="0"/>
</testsuite></testsuites>
"""


def test_parse_junit_variants(tmp_path: Path) -> None:
    xml = tmp_path / "junit.xml"
    xml.write_text(JUNIT_BROWSERS, encoding="utf-8")
    desktop = parse_junit(xml)
    assert [(t["id"], t["variant"]) for t in desktop] == [
        ("tests/test_cart.py::test_add[chromium]", "chromium"),
        ("tests/test_cart.py::test_add[firefox]", "firefox"),
        ("tests/test_api.py::test_health", ""),
    ]
    mobile = parse_junit(xml, mobile=True)
    assert [(t["id"], t["variant"]) for t in mobile][0] == (
        "tests/test_cart.py::test_add[chromium-mobile]",
        "chromium-mobile",
    )
    assert mobile[2]["id"] == "tests/test_api.py::test_health[chromium-mobile]"
    assert {"id", "outcome", "message", "cases", "duration_s", "variant"} <= set(desktop[0])


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("test_x[chromium]", "test_x[chromium-mobile]"),
        ("test_x[chromium-big]", "test_x[chromium-mobile-big]"),
        ("test_x[big-chromium]", "test_x[big-chromium-mobile]"),
        ("test_x[chromiumish]", "test_x[chromiumish-chromium-mobile]"),
        ("test_x", "test_x[chromium-mobile]"),
    ],
)
def test_mobile_name(name: str, expected: str) -> None:
    assert mobile_name(name) == expected
    assert variant_of(f"tests/t.py::{expected}") == "chromium-mobile"


def test_variant_of() -> None:
    assert variant_of("tests/t.py::test_x[webkit]") == "webkit"
    assert variant_of("tests/t.py::test_x[case1-firefox]") == "firefox"
    assert variant_of("tests/t.py::test_x[chromiumish]") == ""
    assert variant_of("tests/t.py::test_x") == ""


def test_ini_addopts_drops_runner_options(tmp_path: Path) -> None:
    assert ini_addopts(tmp_path) is None
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\naddopts = --browser chromium --tracing retain-on-failure --device=Pixel --browser=firefox"
        " --screenshot only-on-failure\n",
        encoding="utf-8",
    )
    assert ini_addopts(tmp_path) == ["--tracing", "retain-on-failure", "--screenshot", "only-on-failure"]
    seeded = Run.open(tmp_path, "r4", TEMPLATE)
    assert "--browser" not in (ini_addopts(seeded.suite) or [])


def test_scope_browsers_and_mobile_device(tmp_path: Path, scope: Scope) -> None:
    assert scope.browsers == ["chromium"] and scope.mobile_device is None
    f = tmp_path / "multi.yaml"
    f.write_text(
        "name: d\ntargets: [{url: 'http://shop:8080'}]\nbrowsers: [Firefox, chromium, firefox]\n"
        "mobile_device: ' iPhone 13 '\n",
        encoding="utf-8",
    )
    multi = Scope.load(f)
    assert multi.browsers == ["firefox", "chromium"] and multi.mobile_device == "iPhone 13"
    f.write_text("name: d\ntargets: [{url: 'http://shop:8080'}]\nbrowsers: webkit\n", encoding="utf-8")
    assert Scope.load(f).browsers == ["webkit"]
    f.write_text("name: d\ntargets: [{url: 'http://shop:8080'}]\nbrowsers: [edge]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown browser"):
        Scope.load(f)


def test_passes_follow_target_and_overrides(tmp_path: Path) -> None:
    f = tmp_path / "t.yaml"
    f.write_text(
        "name: d\ntargets: [{url: 'http://shop:8080'}]\nbrowsers: [chromium, webkit]\nmobile_device: Pixel 7\n",
        encoding="utf-8",
    )
    runner = SuiteRunner(Scope.load(f), {})
    assert runner.passes() == [
        {"name": "desktop", "browsers": ["chromium", "webkit"], "device": None},
        {"name": "mobile", "browsers": ["chromium"], "device": "Pixel 7"},
    ]
    assert runner.passes(["firefox"], "") == [{"name": "desktop", "browsers": ["firefox"], "device": None}]
    assert runner.passes(None, "iPhone 13")[1]["device"] == "iPhone 13"
    with pytest.raises(ValueError, match="unknown browser"):
        runner.passes(["opera"])


async def test_run_builds_one_pytest_call_per_pass(
    tmp_path: Path, scope: Scope, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Run.open(tmp_path, "r5", TEMPLATE)
    runner = SuiteRunner(scope, {})
    calls: list[list[str]] = []

    async def fake_pytest(command: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str, bool]:
        calls.append(command)
        junit = Path(next(c for c in command if c.startswith("--junitxml=")).split("=", 1)[1])
        xml = JUNIT_BROWSERS
        if "--device" in command:  # the mobile pass runs chromium only
            xml = xml.replace(
                '<testcase classname="test_cart" name="test_add[firefox]" file="tests/test_cart.py" time="1"/>', ""
            )
        junit.write_text(xml, encoding="utf-8")
        return (1 if "--device" in command else 0), "ok", False

    monkeypatch.setattr(runner, "_pytest", fake_pytest)
    result = await runner.run(run, browsers=["chromium", "firefox"], device="iPhone 13")
    assert len(calls) == 2
    desktop, mobile = calls
    assert desktop.count("--browser") == 2 and "firefox" in desktop and "--device" not in desktop
    assert mobile[mobile.index("--device") + 1] == "iPhone 13" and mobile.count("--browser") == 1
    addopts = next(c for c in desktop if c.startswith("addopts="))
    assert "--browser" not in addopts and "--tracing" in addopts
    assert result["exit_code"] == 1 and result["variants"] == ["chromium", "firefox", "chromium-mobile"]
    assert result["device"] == "iPhone 13"
    assert [t["variant"] for t in result["tests"]] == ["chromium", "firefox", "", "chromium-mobile", "chromium-mobile"]
    assert len({t["id"] for t in result["tests"]}) == 5
    assert {"exit_code", "timed_out", "elapsed_s", "results_dir", "tests", "output_tail"} <= set(result)
