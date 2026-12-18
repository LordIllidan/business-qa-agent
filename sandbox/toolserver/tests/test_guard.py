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


def load(tmp_path: Path, text: str) -> Scope:
    f = tmp_path / "t.yaml"
    f.write_text(text, encoding="utf-8")
    return Scope.load(f)


POOL = """
name: demo
targets: [{url: 'http://demo-shop:8080'}]
accounts:
  - {role: customer, username: anna@example.test, password_env: PW1}
  - {role: customer, username: jan@example.test, password_env: PW2}
  - {role: customer, id: vip, username: ola@example.test, password_env: PW3}
reset: {url: /__reset, token_env: RESET}
mailbox: {url: 'http://mailpit:8025/'}
"""


def test_account_pool_ids_and_secrets(tmp_path: Path) -> None:
    scope = load(tmp_path, POOL)
    assert [a.id for a in scope.accounts] == ["customer", "customer-2", "vip"]
    env = {"PW1": "pass-one", "PW2": "pass-two", "PW3": "pass-three", "RESET": "reset-token"}
    assert expand_secrets("${secret:customer}", scope, env) == "pass-one"
    assert expand_secrets("${secret:customer-2}/${secret:vip}", scope, env) == "pass-two/pass-three"
    assert redact("pass-one pass-two pass-three reset-token", scope, env) == "*** *** *** ***"


def test_duplicate_or_invalid_account_ids_are_rejected(tmp_path: Path) -> None:
    dup = "name: d\ntargets: [{url: 'http://x'}]\naccounts: [{role: a, username: u}, {role: b, id: a, username: v}]\n"
    with pytest.raises(ValueError, match="duplicate"):
        load(tmp_path, dup)
    with pytest.raises(ValueError, match="invalid account id"):
        load(tmp_path, "name: d\ntargets: [{url: 'http://x'}]\naccounts: [{role: a, id: 'a b', username: u}]\n")


def test_reset_hook_and_mailbox_config(tmp_path: Path) -> None:
    scope = load(tmp_path, POOL)
    assert scope.reset is not None
    assert (scope.reset.url, scope.reset.method) == ("http://demo-shop:8080/__reset", "POST")
    assert scope.reset.token({"RESET": "t0ken"}) == "t0ken"
    assert scope.mailbox_url == "http://mailpit:8025"
    assert "mailpit" in scope.hostnames
    assert check_url("http://mailpit:8025/api/v1/messages", scope, []) is None
    bare = load(tmp_path, "name: d\ntargets: [{url: 'http://x'}]\n")
    assert bare.reset is None and bare.mailbox_url is None
