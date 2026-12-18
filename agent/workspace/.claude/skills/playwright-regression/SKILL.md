---
name: playwright-regression
description: Conventions for the generated pytest-playwright regression suite (write_test / run_tests). Use in the author and verify phases.
---

# Regression suite conventions

The suite is a standalone pytest project: `conftest.py` and `pytest.ini` at the root, tests in
`tests/`. It runs with `--base-url` set, so use relative URLs.

```python
import re

import pytest
from playwright.sync_api import Page, expect


def login(page: Page, username: str, password: str) -> None:
    page.goto("/login")
    page.get_by_label("E-mail").fill(username)
    page.get_by_label("Hasło").fill(password)
    page.get_by_role("button", name="Zaloguj się").click()


@pytest.mark.case("TC-cart-03")
def test_discount_code_applies_only_once(page: Page, account) -> None:
    login(page, *account("customer"))
    page.goto("/products")
    page.get_by_role("button", name="Dodaj do koszyka: Kubek firmowy").click()
    for _ in range(2):
        page.get_by_label("Kod rabatowy").fill("RABAT10")
        page.get_by_role("button", name="Zastosuj kod").click()
    expect(page.get_by_test_id("total")).to_have_text("45,00 zł")
```

## Fixtures (conftest.py)

| Fixture | Use |
|---|---|
| `account("<role>")` | `(username, password)` of the role; the runner maps each role to one account of the pool |
| `unique("prefix")` | data that never collides with earlier runs (`order-3fa2c1`) |
| `cleanup(fn, *args)` | undo what the test created; runs at teardown in reverse order, even when the test fails |
| `axe` | accessibility: `axe.assert_clean(page)` fails on serious/critical WCAG 2.1 A/AA violations (`min_impact=`, `selector=` to narrow); `axe.check(page)` returns the violations |
| `mailbox` | test mailbox: `mailbox.wait_for(to=email, subject=r"zamówienia nr 1042")` returns `{id, subject, to, from_, text, html}`; skipped when no mailbox is configured |

## Beyond the screen

```python
import re

from playwright.sync_api import Page, expect


@pytest.mark.case("TC-journey-purchase-02")
def test_confirmation_email_and_csv_match_the_order(page: Page, account, mailbox) -> None:
    username, password = account("customer")
    login(page, username, password)
    ...  # place the order
    number = re.search(r"nr (\d+)", page.get_by_role("heading").inner_text()).group(1)
    total = page.get_by_test_id("order-total").inner_text()

    mail = mailbox.wait_for(to=username, subject=rf"nr {number}\b")
    assert f"Razem: {total}" in mail["text"]

    with page.expect_download() as download:
        page.get_by_role("link", name="Pobierz potwierdzenie (CSV)").click()
    csv_text = download.value.path().read_text(encoding="utf-8-sig")
    assert total.replace(" zł", "") in csv_text

    response = page.request.get("/cart")  # API / server state with the page's cookies
    expect(response).to_be_ok()
```

- Filter e-mails by something unique to this test (order number, `unique()` address): the mailbox
  keeps messages of earlier runs.
- Set up data through the API when the notes name an endpoint (`page.request.post(...)`) and keep
  the UI steps for the behaviour under test; register the undo with `cleanup`.
- `with page.expect_response(re.compile("/api/orders")) as r:` asserts the call behind a click.

## Rules

- Locators: copy them from the browser action results (`locator=get_by_role(...)`); prefer
  role/label/test id; never CSS on generated classes, never XPath, never nth() unless the list
  order is the behaviour.
- Assertions: web-first `expect(...)` (to_have_text, to_have_url, to_be_visible, to_have_count);
  no `time.sleep`, no `wait_for_timeout`.
- Shared accounts keep state between tests and runs (carts, drafts, settings): bring it to a
  known state at the start of the test (e.g. empty the cart), never assume a clean account.
- Independence: each test creates its own data (`unique("prefix")`), logs in itself, and does
  not depend on another test or on order. Shared steps go into helpers (`tests/pages/<name>.py`
  page objects or functions in the test module).
- Credentials: `account("<role>")` -> (username, password); never hard-code passwords.
- One test per case, `@pytest.mark.case("<id>")` on each; parametrize a family of boundary cases
  with `pytest.mark.parametrize` and list all their ids in the marker.
- The test asserts the REQUIRED behaviour. If the app is wrong, the test is red and the defect is
  reported; never weaken an assertion to make it green.
- Run the file after each change (`run_tests(["test_x.py"], accounts={...})` with the accounts of
  your session); read the failure message, fix the test if the test is wrong (locator, timing,
  data), not the expectation.
- Browsers: the suite runs in every browser of the application and, when it names one, on a mobile
  device (`[chromium-mobile]`). Write steps that work everywhere (no hover-only menus, no fixed
  viewport assumptions); a `kind=mobile` case may check the narrow layout explicitly.
- `write_test` answers with lint findings (the same check gates the run): errors = missing
  `@pytest.mark.case`, no assertion, `time.sleep` / `wait_for_timeout`, XPath, a literal password;
  warnings = CSS selectors, `.nth()/.first/.last`, absolute URLs, `force=True`. Fix errors before
  running; keep warnings only with a reason.
