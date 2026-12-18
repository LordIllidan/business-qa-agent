"""Real Chromium against the demo shop, inside the sandbox image (`just demo && just test-integration`)."""

import json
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


async def login(session: str, username: str, secret: str) -> str:
    snap = await server.browser_open("/login", session=session)
    snap = await server.browser_fill(ref_of(snap, "textbox", "E-mail"), username, session=session)
    snap = await server.browser_fill(ref_of(snap, "textbox", "Hasło"), secret, session=session)
    return await server.browser_click(ref_of(snap, "button", "Zaloguj się"), session=session)


async def place_order(session: str) -> tuple[int, str]:
    snap = await server.browser_open("/products", session=session)
    snap = await server.browser_click(ref_of(snap, "button", "Dodaj do koszyka: Notes A5"), session=session)
    snap = await server.browser_open("/checkout", session=session)
    for field, value in (
        ("Imię i nazwisko", "Anna Nowak"),
        ("Ulica i numer", "Testowa 1"),
        ("Kod pocztowy", "00-950"),
        ("Miasto", "Warszawa"),
    ):
        snap = await server.browser_fill(ref_of(snap, "textbox", field), value, session=session)
    snap = await server.browser_select(ref_of(snap, "combobox", "Sposób dostawy"), ["paczkomat"], session=session)
    snap = await server.browser_check(ref_of(snap, "checkbox", "Akceptuję regulamin"), session=session)
    snap = await server.browser_click(ref_of(snap, "button", "Zamawiam i płacę"), session=session)
    match = re.search(r"Zamówienie nr (\d+)", snap)
    assert match, snap[:2000]
    return int(match.group(1)), snap


async def test_order_confirmation_mail_csv_download_and_fetch() -> None:
    await login("buyer", "anna@example.test", "${secret:customer}")
    order_id, snap = await place_order("buyer")

    listing = json.loads(await server.mail_list(to="anna@example.test", last=20))
    mine = [m for m in listing["messages"] if m["subject"] == f"Potwierdzenie zamówienia nr {order_id}"]
    assert mine, listing
    message = json.loads(await server.mail_read(mine[0]["id"]))
    assert "Razem:" in message["text"] and "Notes A5" in message["text"]

    download = json.loads(await server.browser_download(ref_of(snap, "link", "Pobierz potwierdzenie (CSV)"), "buyer"))
    assert download["filename"] == f"zamowienie-{order_id}.csv" and download["size"] > 0
    assert "Razem" in download["text_preview"] and "Notes A5" in download["text_preview"]
    assert (server.current_run().root / download["path"]).exists()

    fetched = json.loads(await server.browser_fetch("/cart", session="buyer"))
    assert fetched["status"] == 200 and "Koszyk" in fetched["body"]
    assert fetched["action"].startswith("a-buyer-")
    blocked = await server.browser_fetch("https://example.com/", session="buyer")
    assert blocked.startswith("blocked:")


async def test_reset_hook_empties_orders() -> None:
    await login("resetter", "anna@example.test", "${secret:customer}")
    await place_order("resetter")
    assert await server.reset_application() == {"status": 204}
    snap = await server.browser_open("/orders", session="resetter")
    assert "Nie masz jeszcze zamówień" in snap


async def test_lint_tests_flags_a_weak_test() -> None:
    result = await server.write_test("test_weak.py", "def test_weak(page):\n    page.goto('/cart')\n")
    assert "no-case-marker" in result and "no-assertion" in result
    report = json.loads(await server.lint_tests())
    assert {f["rule"] for f in report["findings"]} >= {"no-case-marker", "no-assertion"}
    assert report["tests"][0]["id"] == "tests/test_weak.py::test_weak"


POOL_TEST = """
import pytest
from playwright.sync_api import Page, expect


@pytest.mark.case("TC-login-01")
def test_logs_in_with_the_assigned_account(page: Page, account) -> None:
    username, password = account("customer")
    page.goto("/login")
    page.get_by_label("E-mail").fill(username)
    page.get_by_label("Hasło").fill(password)
    page.get_by_role("button", name="Zaloguj się").click()
    expect(page.get_by_text("Zalogowano: Jan Kowalski")).to_be_visible()
"""


async def test_run_tests_uses_the_assigned_pool_account() -> None:
    await server.write_test("test_pool.py", POOL_TEST)
    result = json.loads(await server.run_tests(["test_pool.py"], accounts={"customer": "customer-2"}))
    assert [t["outcome"] for t in result["tests"]] == ["passed"], result["output_tail"]
    assert "ERROR" in await server.run_tests(["test_pool.py"], accounts={"customer": "nobody"})
