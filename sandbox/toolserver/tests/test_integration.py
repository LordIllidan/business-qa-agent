"""Real Chromium against the demo shop, inside the sandbox image (`just demo && just test-integration`)."""

import os
import re
from pathlib import Path

import pytest

if not Path(os.environ.get("TARGET_FILE", "/config/target.yaml")).exists():
    pytest.skip("runs inside the sandbox image (just test-integration)", allow_module_level=True)

os.environ.setdefault("OUT_DIR", "/tmp/qa-integration")  # noqa: S108 - container tmpfs

from toolserver import server  # noqa: E402 - needs OUT_DIR first
from toolserver.suite import Run, SuiteRunner  # noqa: E402

pytestmark = pytest.mark.integration


def ref_of(snapshot: str, role: str, name: str) -> str:
    match = re.search(rf'{role} "{re.escape(name)}"[^\n]*\[ref=(\w+)\]', snapshot)
    assert match, f"{role} {name!r} not in snapshot:\n{snapshot[:3000]}"
    return match.group(1)


@pytest.fixture(autouse=True)
async def fresh_run():
    await server.activate(f"it-{os.urandom(3).hex()}")
    yield
    await server.POOL.stop()


async def test_login_flow_records_resilient_locators() -> None:
    snap = await server.browser_open("/login", session="customer")
    assert "action=a-customer-001" in snap and "[ref=" in snap
    snap = await server.browser_fill(ref_of(snap, "textbox", "E-mail"), "anna@example.test", session="customer")
    snap = await server.browser_fill(ref_of(snap, "textbox", "Hasło"), "${secret:customer}", session="customer")
    assert os.environ["QA_CUSTOMER_PASSWORD"] not in snap
    snap = await server.browser_click(ref_of(snap, "button", "Zaloguj się"), session="customer")
    assert "Zalogowano: Anna Nowak" in snap
    assert 'locator=get_by_role("button", name="Zaloguj się")' in snap

    actions = await server.browser_actions(session="customer")
    assert "${secret:customer}" in actions and os.environ["QA_CUSTOMER_PASSWORD"] not in actions
    assert 'get_by_role(\\"textbox\\", name=\\"E-mail\\")' in actions or "get_by_label" in actions


async def test_out_of_scope_requests_and_forbidden_actions_are_blocked() -> None:
    assert "out of scope" in await server.browser_open("https://example.com/", session="admin")
    snap = await server.browser_open("/login", session="admin")
    snap = await server.browser_fill(ref_of(snap, "textbox", "E-mail"), "admin@example.test", session="admin")
    snap = await server.browser_fill(ref_of(snap, "textbox", "Hasło"), "${secret:admin}", session="admin")
    await server.browser_click(ref_of(snap, "button", "Zaloguj się"), session="admin")
    snap = await server.browser_open("/admin/orders", session="admin")
    result = await server.browser_click(ref_of(snap, "button", "Usuń wszystkie zamówienia"), session="admin")
    assert result.startswith("blocked:")

    browser = await server.POOL.session("admin")
    await browser.page.evaluate("fetch('https://example.com/x').catch(() => 0)")
    await browser.page.wait_for_timeout(500)
    assert any("example.com" in b for b in browser.blocked)


TEST_FILE = """
import re

import pytest
from playwright.sync_api import Page, expect


def login(page: Page, username: str, password: str) -> None:
    page.goto("/login")
    page.get_by_label("E-mail").fill(username)
    page.get_by_label("Hasło").fill(password)
    page.get_by_role("button", name="Zaloguj się").click()


def empty_cart(page: Page) -> None:
    page.goto("/cart")
    remove = page.get_by_role("button", name=re.compile("^Usuń z koszyka"))
    while remove.count():
        remove.first.click()
    expect(page.get_by_text("Koszyk jest pusty")).to_be_visible()


@pytest.mark.case("TC-cart-01")
def test_add_to_cart(page: Page, account) -> None:
    login(page, *account("customer"))
    empty_cart(page)
    page.goto("/products")
    page.get_by_role("button", name="Dodaj do koszyka: Notes A5").click()
    expect(page.get_by_test_id("subtotal")).to_contain_text("19,99")


@pytest.mark.case("TC-cart-02")
def test_discount_applies_once(page: Page, account) -> None:
    login(page, *account("customer"))
    empty_cart(page)
    page.goto("/products")
    page.get_by_role("button", name="Dodaj do koszyka: Kubek firmowy").click()
    for _ in range(2):
        page.get_by_label("Kod rabatowy").fill("RABAT10")
        page.get_by_role("button", name="Zastosuj kod").click()
    expect(page.get_by_test_id("total")).to_have_text("45,00 zł", timeout=3000)
"""


async def test_suite_runner_reports_pass_and_the_planted_defect() -> None:
    result = await server.write_test("test_cart.py", TEST_FILE)
    assert result.startswith("wrote tests/test_cart.py")
    run: Run = server.current_run()
    outcome = await SuiteRunner(server.SCOPE).run(run, ["test_cart.py"])
    by_id = {t["id"].split("::")[-1].split("[")[0]: t for t in outcome["tests"]}  # [chromium]
    assert by_id["test_add_to_cart"]["outcome"] == "passed", outcome["output_tail"]
    assert by_id["test_add_to_cart"]["cases"] == ["TC-cart-01"]
    assert by_id["test_discount_applies_once"]["outcome"] == "failed"  # demo defect 1
    assert os.environ["QA_CUSTOMER_PASSWORD"] not in outcome["output_tail"]
    assert any(Path(run.root, outcome["results_dir"], "artifacts").rglob("trace.zip"))
