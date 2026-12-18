"""Operator review during the `--review-scope` pause.

When a run pauses after the test scope, `review.yaml` is written next to `test-scope.md`. The
operator answers questions, confirms or drops cases, edits them, excludes requirements, adds
cases and leaves notes; `resume` validates the file, applies it to the checkpointed state as if
the plan node had produced it (so the author fan-out is recomputed from the reviewed scope) and
renames it to `review.applied.yaml`.
"""

from __future__ import annotations

import json
from typing import Any

import yaml
from pydantic import ValidationError

from .state import Answer, TestCase
from .trace import active_cases, features_of, requirements_of

DECISIONS = ("confirm", "drop", "manual", "")
EDITABLE = {
    "title",
    "kind",
    "priority",
    "role",
    "preconditions",
    "steps",
    "expected",
    "requirement_refs",
    "oracle",
    "oracle_note",
    "automate",
}


def _q(text: str) -> str:
    """A YAML-safe one-line scalar (JSON strings are valid YAML)."""
    return json.dumps(text, ensure_ascii=False)


def _comment(text: str, limit: int = 110) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def review_template(state: dict[str, Any], run_id: str) -> str:
    lines = [
        "# Operator review of the test scope (see test-scope.md). Edit, save, then:",
        f"#   qa-agent resume {run_id}        (just resume {run_id})",
        "# Every section is optional; values left empty change nothing. Invalid entries stop the resume",
        "# with a list of errors, nothing is applied until the whole file is valid.",
        "",
        "# Answers to the agent's questions. An answer overrides the assumption the tests would use;",
        "# when it changes an expected result, also fix the case under `edit`.",
        "answers:",
    ]
    questions = state.get("questions", [])
    if questions:
        for i, q in enumerate(questions, 1):
            lines.append(f'  Q{i}: ""   # {_comment(q["question"])} | assumption: {_comment(q["assumption"], 60)}')
    else:
        lines[-1] += " {}"
    lines += [
        "",
        "# Decision per case: confirm (the expected result is right; removes it from 'cases to review'),",
        "# drop (retire it), manual (keep it, do not automate), empty = no decision.",
        "cases:",
    ]
    cases = active_cases(state)
    for c in cases:
        flag = "" if c.get("oracle", "requirement") == "requirement" else f" [oracle: {c.get('oracle')}]"
        lines.append(f'  {c["id"]}: ""   # {_comment(c["title"], 80)}{flag}')
    if not cases:
        lines[-1] += " {}"
    lines += [
        "",
        "# Field changes per case id, e.g.:",
        "#   TC-cart-02:",
        '#     expected: "The cart rejects the 11th item with a message"',
        "#     priority: P1",
        f"# Editable fields: {', '.join(sorted(EDITABLE))}.",
        "edit: {}",
        "",
        "# Requirements to leave out of the scope, with the reason, e.g.  US-7.2: needs a real payment provider",
        "exclude: {}",
        "",
        "# New cases (feature_id, title, kind, priority, steps, expected, requirement_refs or oracle_note), e.g.:",
        "#   - feature_id: cart",
        '#     title: "Quantity field rejects 0"',
        "#     kind: boundary",
        "#     priority: P2",
        '#     steps: ["Open the cart", "Set the quantity to 0"]',
        '#     expected: "An error message, the quantity stays 1"',
        "#     requirement_refs: [US-2.1]",
        "add: []",
        "",
        "# Free text for the agent (priorities, environment quirks, things not to touch).",
        'notes: ""',
    ]
    return "\n".join(lines) + "\n"


class ReviewError(ValueError):
    def __init__(self, errors: list[str]) -> None:
        super().__init__("\n".join(errors))
        self.errors = errors


def _next_id(feature_id: str, used: set[str]) -> str:
    n = 1
    while f"TC-{feature_id}-{n:02d}" in used:
        n += 1
    return f"TC-{feature_id}-{n:02d}"


def apply_review(state: dict[str, Any], text: str) -> tuple[dict[str, Any], list[str]]:
    """(state update, human-readable summary). Raises ReviewError listing every invalid entry."""
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise ReviewError(["review.yaml must be a mapping"])
    errors: list[str] = []
    summary: list[str] = []
    update: dict[str, list[dict[str, Any]]] = {
        "answers": [],
        "test_cases": [],
        "retired_cases": [],
        "requirement_exclusions": [],
        "notes": [],
    }
    cases = {c["id"]: c for c in active_cases(state)}
    features = {f["id"] for f in features_of(state)}
    requirements = {r["id"] for r in requirements_of(state)}
    questions = state.get("questions", [])
    changed: dict[str, dict[str, Any]] = {}

    def section(name: str, kind: type) -> Any:
        value = data.get(name)
        if value is None:
            return kind()
        if not isinstance(value, kind):
            errors.append(f"{name}: expected a {'mapping' if kind is dict else 'list' if kind is list else 'text'}")
            return kind()
        return value

    def check_refs(where: str, refs: list[str]) -> None:
        unknown = [r for r in refs if requirements and r not in requirements]
        if unknown:
            errors.append(f"{where}: unknown requirement ids {unknown}")

    for key, answer in section("answers", dict).items():
        if answer in (None, ""):
            continue
        number = str(key).removeprefix("Q")
        if not number.isdigit() or not 1 <= int(number) <= len(questions):
            errors.append(f"answers.{key}: no such question (Q1..Q{len(questions)})")
            continue
        update["answers"].append(Answer(question=int(number), answer=str(answer).strip()).model_dump())
        summary.append(f"answered Q{number}")

    for case_id, decision in section("cases", dict).items():
        decision = (decision or "").strip() if isinstance(decision, str) else decision
        if decision not in DECISIONS:
            errors.append(f"cases.{case_id}: {decision!r} is not one of confirm / drop / manual")
        elif case_id not in cases:
            errors.append(f"cases.{case_id}: no such active case")
        elif decision == "drop":
            update["retired_cases"].append({"case_id": case_id, "reason": "dropped in the operator review"})
            summary.append(f"dropped {case_id}")
        elif decision:
            fields = {"reviewed": True} if decision == "confirm" else {"automate": False}
            changed.setdefault(case_id, {}).update(fields)
            summary.append(f"{decision} {case_id}")

    for case_id, fields in section("edit", dict).items():
        if case_id not in cases:
            errors.append(f"edit.{case_id}: no such active case")
            continue
        if not isinstance(fields, dict) or not fields:
            errors.append(f"edit.{case_id}: expected a mapping of fields")
            continue
        bad = sorted(set(fields) - EDITABLE)
        if bad:
            errors.append(f"edit.{case_id}: fields {bad} cannot be edited")
            continue
        # A human edit is a reviewed expectation.
        changed.setdefault(case_id, {}).update({**fields, "reviewed": True})
        summary.append(f"edited {case_id} ({', '.join(sorted(fields))})")

    for case_id, fields in changed.items():
        try:
            case = TestCase.model_validate({**cases[case_id], **fields})
        except ValidationError as exc:
            errors.append(f"edit.{case_id}: {exc.errors()[0]['loc']}: {exc.errors()[0]['msg']}")
            continue
        check_refs(f"edit.{case_id}", case.requirement_refs)
        update["test_cases"].append(case.model_dump())

    for requirement_id, reason in section("exclude", dict).items():
        if requirement_id not in requirements:
            errors.append(f"exclude.{requirement_id}: no such requirement")
        elif not reason or not str(reason).strip():
            errors.append(f"exclude.{requirement_id}: give the reason")
        else:
            update["requirement_exclusions"].append({"requirement_id": requirement_id, "reason": str(reason).strip()})
            summary.append(f"excluded {requirement_id}")

    used = {c["id"] for c in state.get("test_cases", [])}
    for i, raw in enumerate(section("add", list), 1):
        where = f"add[{i}]"
        if not isinstance(raw, dict):
            errors.append(f"{where}: expected a mapping")
            continue
        feature_id = str(raw.get("feature_id", ""))
        if feature_id not in features:
            errors.append(f"{where}: unknown feature_id {feature_id!r}; known: {sorted(features)}")
            continue
        fields = {"oracle": "requirement" if raw.get("requirement_refs") else "observed", **raw}
        if fields["oracle"] != "requirement":
            fields.setdefault("oracle_note", "added by the operator review")
        try:
            case = TestCase.model_validate({**fields, "id": _next_id(feature_id, used), "reviewed": True})
        except ValidationError as exc:
            errors.append(f"{where}: {exc.errors()[0]['loc']}: {exc.errors()[0]['msg']}")
            continue
        check_refs(where, case.requirement_refs)
        used.add(case.id)
        update["test_cases"].append(case.model_dump())
        summary.append(f"added {case.id}")

    notes = section("notes", str).strip()
    if notes:
        update["notes"].append({"phase": "review", "title": "Operator review", "body": notes})
        summary.append("added notes")

    if errors:
        raise ReviewError(errors)
    return {k: v for k, v in update.items() if v}, summary
