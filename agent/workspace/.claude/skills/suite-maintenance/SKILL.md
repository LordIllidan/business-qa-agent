---
name: suite-maintenance
description: How to triage a regression test that fails against a new version of the application - UI change vs regression vs requirement change - and fix it without hiding defects. Use in the maintain and fix phases.
---

# Suite maintenance

A red baseline test means one of three things changed: the page, the application's behaviour or
the requirement. Decide which before editing anything.

## Triage

1. Read the failure message (`run_tests` output, junit message): locator not found / timeout vs an
   assertion with expected and actual values.
2. Walk the test's steps in the browser with the same account.
3. Classify:

| Evidence | Classification | Action |
|---|---|---|
| Element renamed/moved, extra step, new dialog; the business outcome is unchanged | `ui_change` | update locators and steps, keep the assertion |
| Outcome contradicts a requirement that did not change | `regression` | `report_defect` (cite the test), keep the test red, `record_maintenance` with the defect id |
| The documents' diff changes the expected behaviour | `requirement_change` | update the assertion, cite the requirement id |
| Test depended on data, order or timing | `test_bug` | make it independent (`unique`, `cleanup`, reset the account's state) |
| Environment down, seed data missing | `environment` | note it; do not edit the assertion |

## Never

- Weaken an assertion (`to_contain_text` instead of `to_have_text`, a wider regex, a removed check)
  to turn a red test green without evidence that the requirement changed.
- Delete a test; retire its case in the plan phase instead (`retire_test_case`, with the reason).
