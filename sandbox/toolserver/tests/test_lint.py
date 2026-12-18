from pathlib import Path

import pytest

from toolserver.lint import lint_source, lint_suite
from toolserver.scope import Scope
from toolserver.suite import Run

TEMPLATE = Path(__file__).resolve().parents[2] / "suite-template"
BASE = "http://shop:8080"

GOOD = """
import pytest
from playwright.sync_api import Page, expect


def assert_total(page: Page, value: str) -> None:
    expect(page.get_by_test_id("total")).to_have_text(value)


@pytest.mark.case("TC-cart-01")
def test_add(page: Page) -> None:
    page.goto("/cart")
    expect(page.get_by_role("heading", name="Koszyk")).to_be_visible()


@pytest.mark.case("TC-cart-02", "TC-cart-03")
def test_helper_asserts(page: Page) -> None:
    assert_total(page, "45,00 zł")


class TestOrders:
    @pytest.mark.case("TC-orders-01")
    def test_status(self, page: Page) -> None:
        assert page.url
"""


def rules(text: str, secrets: list[str] | None = None) -> list[tuple[str, str, str]]:
    return [(f["rule"], f["severity"], f["test"]) for f in lint_source("tests/test_x.py", text, secrets or [], BASE)]


def test_clean_file_has_no_findings() -> None:
    assert rules(GOOD) == []


def test_missing_case_marker_and_assertion() -> None:
    text = "def test_nothing(page):\n    page.goto('/cart')\n"
    assert rules(text) == [
        ("no-assertion", "error", "test_nothing"),
        ("no-case-marker", "error", "test_nothing"),
    ]


def test_marker_without_string_ids_counts_as_missing() -> None:
    text = "import pytest\n@pytest.mark.case()\ndef test_a(page):\n    assert True\n"
    assert ("no-case-marker", "error", "test_a") in rules(text)


@pytest.mark.parametrize(
    ("line", "rule", "severity"),
    [
        ("time.sleep(2)", "sleep", "error"),
        ("page.wait_for_timeout(500)", "sleep", "error"),
        ("page.locator('xpath=//button').click()", "xpath", "error"),
        ("page.locator('//div[2]').click()", "xpath", "error"),
        ("page.locator('.btn-primary').click()", "css-selector", "warning"),
        ("page.locator('#submit').click()", "css-selector", "warning"),
        ("page.get_by_role('button').nth(1).click()", "nth", "warning"),
        ("page.get_by_role('button').first.click()", "nth", "warning"),
        ("page.goto('http://shop:8080/cart')", "absolute-url", "warning"),
        ("page.get_by_role('button').click(force=True)", "force-click", "warning"),
        ("page.get_by_label('Hasło').fill('Klient123!')", "hardcoded-secret", "error"),
    ],
)
def test_rules(line: str, rule: str, severity: str) -> None:
    text = f"import time\nimport pytest\n@pytest.mark.case('TC-a-01')\ndef test_a(page):\n    {line}\n    assert True\n"
    assert (rule, severity, "test_a") in rules(text, ["Klient123!"])


def test_syntax_error() -> None:
    assert rules("def test_a(:\n") == [("syntax", "error", "")]


def test_helper_modules_skip_test_rules() -> None:
    findings = lint_source("tests/pages/cart.py", "def open_cart(page):\n    page.goto('/cart')\n", [], BASE)
    assert findings == []


def test_lint_suite_lists_tests_with_case_ids(tmp_path: Path) -> None:
    target = tmp_path / "target.yaml"
    target.write_text(
        f"name: d\ntargets: [{{url: '{BASE}'}}]\naccounts: [{{role: customer, username: a@x, password_env: PW}}]\n",
        encoding="utf-8",
    )
    scope = Scope.load(target)
    run = Run.open(tmp_path, "r1", TEMPLATE)
    (run.tests / "test_cart.py").write_text(GOOD, encoding="utf-8")
    (run.tests / "test_bad.py").write_text("def test_b(page):\n    page.fill('#p', 'sekret123')\n", encoding="utf-8")
    result = lint_suite(run, scope, {"PW": "sekret123"})
    ids = {t["id"]: t["cases"] for t in result["tests"]}
    assert ids["tests/test_cart.py::test_add"] == ["TC-cart-01"]
    assert ids["tests/test_cart.py::TestOrders::test_status"] == ["TC-orders-01"]
    assert ids["tests/test_bad.py::test_b"] == []
    bad = {f["rule"] for f in result["findings"] if f["file"] == "tests/test_bad.py"}
    assert {"no-case-marker", "no-assertion", "hardcoded-secret"} <= bad
    assert "sekret123" not in str(result)
    assert result["errors"] == 3
