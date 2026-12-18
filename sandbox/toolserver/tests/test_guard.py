import ipaddress
from pathlib import Path

import pytest

from toolserver.guard import check_action, check_url, expand_secrets, redact, suite_path
from toolserver.scope import Scope


@pytest.fixture
def scope(tmp_path: Path) -> Scope:
    f = tmp_path / "target.yaml"
    f.write_text(
        """
name: demo
targets:
  - url: http://demo-shop:8080/
hosts:
  - 172.30.0.0/24
exclude_paths:
  - /admin/purge
forbidden_actions:
  - "(?i)usuń wszystkie"
accounts:
  - role: customer
    username: anna@example.test
    password_env: QA_CUSTOMER_PASSWORD
  - role: admin
    username: admin@example.test
    password_env: QA_ADMIN_PASSWORD
limits:
  actions_per_minute: 60
""",
        encoding="utf-8",
    )
    return Scope.load(f)


RESOLVED = [ipaddress.ip_network("172.30.0.0/24")]
ENV = {"QA_CUSTOMER_PASSWORD": "Klient123!"}


def test_scope_loads(scope: Scope) -> None:
    assert scope.base_url == "http://demo-shop:8080"
    assert scope.account("customer").env_key == "QA_CUSTOMER"
    assert scope.actions_per_minute == 60


@pytest.mark.parametrize(
    "url",
    ["http://demo-shop:8080/cart", "http://172.30.0.9/api", "about:blank", "data:text/html,x", "http://localhost:9/x"],
)
def test_allowed_urls(scope: Scope, url: str) -> None:
    assert check_url(url, scope, RESOLVED) is None


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("https://google.com/", "out of scope"),
        ("http://10.0.0.1/", "out of scope"),
        ("http://demo-shop:8080/admin/purge", "excluded"),
        ("file:///etc/passwd", "scheme"),
        ("javascript:alert(1)", "scheme"),
    ],
)
def test_blocked_urls(scope: Scope, url: str, reason: str) -> None:
    assert reason in (check_url(url, scope, RESOLVED) or "")


def test_forbidden_actions(scope: Scope) -> None:
    assert check_action('get_by_role("button", name="Usuń wszystkie zamówienia")', scope)
    assert check_action('get_by_role("button", name="Anuluj")', scope) is None


def test_secrets_are_expanded_and_redacted(scope: Scope) -> None:
    assert expand_secrets("${secret:customer}", scope, ENV) == "Klient123!"
    assert expand_secrets("plain", scope, ENV) == "plain"
    with pytest.raises(ValueError, match="unknown account role"):
        expand_secrets("${secret:nobody}", scope, ENV)
    with pytest.raises(ValueError, match="QA_ADMIN_PASSWORD"):
        expand_secrets("${secret:admin}", scope, ENV)
    assert redact("value: Klient123!", scope, ENV) == "value: ***"


@pytest.mark.parametrize("path", ["test_cart.py", "pages/cart.py", "tests/../x.py"])
def test_suite_path(tmp_path: Path, path: str) -> None:
    if ".." in path:
        with pytest.raises(ValueError):
            suite_path(tmp_path, path)
    else:
        assert suite_path(tmp_path, path).is_relative_to(tmp_path)


@pytest.mark.parametrize("path", ["/etc/passwd", "../conftest.py", "Test.py", "a/b/c.py", "x.sh", "Pages/x.py"])
def test_suite_path_rejects(tmp_path: Path, path: str) -> None:
    with pytest.raises(ValueError):
        suite_path(tmp_path, path)
