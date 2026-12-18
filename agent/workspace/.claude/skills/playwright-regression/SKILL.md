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
- Run the file after each change (`run_tests(["test_x.py"])`); read the failure message, fix the
  test if the test is wrong (locator, timing, data), not the expectation.
