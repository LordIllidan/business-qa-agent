"""Static checks of the generated regression suite (no browser, no execution).

The agent writes tests; this gate catches the habits that make a suite worthless or fragile
before a human ever reads it: tests that assert nothing, sleeps, XPath, hard-coded passwords,
tests not traceable to a test case. Errors must be fixed; warnings are reported.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from .guard import redact, secrets_of
from .scope import Scope

ASSERTING_PREFIXES = ("assert_", "expect_", "check_", "verify_")
CSS_HINT_RE = re.compile(r"[.#>\[]|:nth")


def _finding(file: str, test: str, line: int, rule: str, severity: str, message: str) -> dict[str, Any]:
    return {"file": file, "test": test, "line": line, "rule": rule, "severity": severity, "message": message}


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _dotted(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    return ""


def _case_ids(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    ids: list[str] = []
    for decorator in func.decorator_list:
        if isinstance(decorator, ast.Call) and _dotted(decorator.func).endswith("mark.case"):
            ids += [a.value for a in decorator.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
    return ids


def _test_functions(tree: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    found: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test_"):
            found.append((node.name, node))
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) and item.name.startswith("test_"):
                    found.append((f"{node.name}::{item.name}", item))
    return found


def _asserts(func: ast.AST) -> bool:
    for node in ast.walk(func):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name == "expect" or name.startswith(ASSERTING_PREFIXES):
                return True
    return False


def _owner(tests: list[tuple[str, ast.AST]], line: int) -> str:
    for name, func in tests:
        if func.lineno <= line <= (func.end_lineno or func.lineno):
            return name
    return ""


def _string_arg(node: ast.Call) -> str | None:
    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
        return node.args[0].value
    return None


def lint_source(file: str, text: str, secrets: list[str], base_url: str) -> list[dict[str, Any]]:
    """Findings for one suite file. Test rules apply only to test_*.py modules."""
    findings: list[dict[str, Any]] = []
    try:
        tree = ast.parse(text, filename=file)
    except SyntaxError as exc:
        return [_finding(file, "", exc.lineno or 0, "syntax", "error", f"does not parse: {exc.msg}")]
    is_test_module = Path(file).name.startswith("test_")
    tests = _test_functions(tree) if is_test_module else []

    for name, func in tests:
        if not _case_ids(func):
            findings.append(
                _finding(file, name, func.lineno, "no-case-marker", "error", 'add @pytest.mark.case("TC-...")')
            )
        if not _asserts(func):
            findings.append(
                _finding(
                    file,
                    name,
                    func.lineno,
                    "no-assertion",
                    "error",
                    "the test checks nothing: add expect(...) / assert on the business outcome",
                )
            )

    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Call):
            name = _call_name(node)
            dotted = _dotted(node.func)
            if dotted == "time.sleep" or name == "wait_for_timeout" or (name == "sleep" and dotted == "sleep"):
                findings.append(
                    _finding(
                        file,
                        _owner(tests, line),
                        line,
                        "sleep",
                        "error",
                        "no fixed waits: use web-first assertions (expect(...).to_...)",
                    )
                )
            if name == "locator":
                selector = _string_arg(node)
                if selector is not None:
                    if selector.startswith(("xpath=", "//")):
                        findings.append(
                            _finding(
                                file,
                                _owner(tests, line),
                                line,
                                "xpath",
                                "error",
                                "no XPath: use get_by_role / get_by_label / get_by_test_id",
                            )
                        )
                    elif CSS_HINT_RE.search(selector):
                        findings.append(
                            _finding(
                                file,
                                _owner(tests, line),
                                line,
                                "css-selector",
                                "warning",
                                f"CSS selector {selector!r}: prefer role/label/test id locators",
                            )
                        )
            if name == "nth":
                findings.append(
                    _finding(file, _owner(tests, line), line, "nth", "warning", "position-based locator (nth)")
                )
            if any(
                k.arg == "force" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords
            ):
                findings.append(
                    _finding(
                        file,
                        _owner(tests, line),
                        line,
                        "force-click",
                        "warning",
                        "force=True skips actionability checks and can hide real defects",
                    )
                )
        elif isinstance(node, ast.Attribute) and node.attr in ("first", "last") and isinstance(node.ctx, ast.Load):
            findings.append(
                _finding(file, _owner(tests, line), line, "nth", "warning", f"position-based locator (.{node.attr})")
            )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if base_url and node.value.startswith(base_url):
                findings.append(
                    _finding(
                        file,
                        _owner(tests, line),
                        line,
                        "absolute-url",
                        "warning",
                        "use a relative URL; the base URL comes from --base-url",
                    )
                )
            if any(secret in node.value for secret in secrets):
                findings.append(
                    _finding(
                        file,
                        _owner(tests, line),
                        line,
                        "hardcoded-secret",
                        "error",
                        'a password is hard-coded: use account("<role>")',
                    )
                )
    findings.sort(key=lambda f: (f["line"], f["rule"]))
    return findings


def lint_suite(run: Any, scope: Scope, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Tests (with their case ids) and findings of the whole suite of a run."""
    secrets = secrets_of(scope, env)
    tests: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    for path in sorted(run.tests.rglob("*.py")):
        if path.name == "__init__.py" or "__pycache__" in path.parts:
            continue
        rel = path.relative_to(run.suite).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        findings += lint_source(rel, text, secrets, scope.base_url)
        if path.name.startswith("test_"):
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            for name, func in _test_functions(tree):
                tests.append({"id": f"{rel}::{name}", "file": rel, "name": name, "cases": _case_ids(func)})
    for finding in findings:
        finding["message"] = redact(finding["message"], scope, env)
    errors = sum(f["severity"] == "error" for f in findings)
    return {"tests": tests, "findings": findings, "errors": errors, "warnings": len(findings) - errors}
