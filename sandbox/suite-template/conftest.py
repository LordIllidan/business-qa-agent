"""Shared fixtures of the generated regression suite.

Run it against any environment:
    pip install -r requirements.txt && playwright install chromium
    QA_CUSTOMER_USERNAME=... QA_CUSTOMER_PASSWORD=... pytest --base-url https://staging.example.test
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable

import pytest


@pytest.fixture
def account() -> Callable[[str], tuple[str, str]]:
    """account("customer") -> (username, password) from QA_<ROLE>_USERNAME / QA_<ROLE>_PASSWORD."""

    def get(role: str) -> tuple[str, str]:
        key = "QA_" + re.sub(r"[^A-Za-z0-9]", "_", role).upper()
        username, password = os.environ.get(f"{key}_USERNAME"), os.environ.get(f"{key}_PASSWORD")
        if not username or not password:
            pytest.skip(f"set {key}_USERNAME and {key}_PASSWORD to run tests for role {role!r}")
        return username, password

    return get


@pytest.fixture
def unique() -> Callable[[str], str]:
    """unique("order") -> "order-<random>": test data that never collides with earlier runs."""

    def make(prefix: str) -> str:
        return f"{prefix}-{os.urandom(3).hex()}"

    return make


@pytest.fixture(autouse=True)
def _case_ids(request: pytest.FixtureRequest, record_property: Callable[[str, object], None]) -> None:
    for marker in request.node.iter_markers("case"):
        for case_id in marker.args:
            record_property("case", case_id)
