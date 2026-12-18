---
name: defect-reporting
description: When something is a defect, how to report it with evidence and calibrate severity, and how to verify one independently. Use whenever report_defect or submit_verdict is next.
---

# Defects

## Is it a defect?

Report when the behaviour contradicts a requirement, a documented rule, a rule the application
itself states (labels, messages), or an obvious expectation (data loss, wrong totals, crash, 5xx,
a role doing what it must not). Do not report: wording/style preferences, missing features
nobody asked for, problems caused by your own test data or timing.

## Report

- Title: what is wrong, in business terms ("Kod RABAT10 można użyć wielokrotnie").
- Steps: minimal, numbered, from a clean session; include the data used.
- Expected (with requirement id) vs actual (exact values/messages).
- Oracle: `requirement` (cite `requirement_refs`), `observed` or `inferred`. A defect without a
  requirement is still valid when the expectation is obvious (wrong total, data loss, 5xx), but say so.
- Category: `functional` (default), `accessibility` (WCAG: cite the axe rule id and the element),
  `compatibility` (only in one browser or on the mobile device: name it, show it works elsewhere).
- Evidence: action ids from browser tools (`a-<session>-NNN`), a screenshot of the wrong state,
  the failing test `test_x.py::test_y`.

## Severity (business impact)

| Severity | Meaning |
|---|---|
| blocker | main flow impossible, no workaround |
| critical | money/data wrong or lost, permission breach |
| major | rule broken in an important flow, workaround exists |
| minor | secondary flow, cosmetic data issue, wrong message |
| trivial | typo, layout |

## Verification (independent)

Reproduce from a fresh session. Look for counter-evidence: intended behaviour in the documents,
stale data, a race in the test, a different role's permissions, another session using the same
account at the same time. For an `inferred` oracle, ask whether a product owner would agree. Confirm only what you reproduced
yourself, with your own action ids or screenshots.
