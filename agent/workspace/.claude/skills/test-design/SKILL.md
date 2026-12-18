---
name: test-design
description: Test design techniques and prioritisation for writing the test scope and test cases. Use in the plan phase.
---

# Test design

## Techniques -> cases

| Rule shape | Technique | Cases |
|---|---|---|
| Ranges, limits, amounts ("1-10 items", "from 200 PLN") | Boundary values | min-1, min, max, max+1; exactly the threshold |
| Classes of input (valid/invalid formats) | Equivalence partitioning | one valid per class, one per invalid class |
| Several conditions combine (role x status x flag) | Decision table | one case per meaningful column |
| Objects with states (new -> paid -> cancelled) | State transitions | every allowed transition + one forbidden |
| Roles | Permission matrix | allowed action per role + one denied (UI and direct URL) |
| "Only once", "unique" | Repetition | do it twice, check the second has no effect |
| End-to-end value | Happy path | the main business flow, asserted on the outcome (total, status, history) |

| Values cross features (amount, status, owner) | End-to-end journey | the value at every hand-over: cart -> order -> e-mail -> admin list |
| Accessibility (WCAG 2.1 AA, a requirement or a public-facing form) | `kind=accessibility` | axe check of each key screen and its error state; keyboard-only path of the main flow |
| Mobile users (the application names a mobile device) | `kind=mobile` | the main flow on the device: every step reachable and tappable, totals visible |

## Oracle: where does the expected result come from?

| oracle | When | Consequence |
|---|---|---|
| `requirement` | the expected result is stated by the cited requirement ids | the test is evidence |
| `observed` | no requirement; you saw the application do it | listed for human review: the test may lock in a bug |
| `inferred` | no requirement; you expect it (common sense, domain rules) | listed for human review; write `oracle_note` |

Never turn observed behaviour into `requirement`. When a requirement is ambiguous, pick an
assumption, `ask_question`, and cite the question's assumption in `oracle_note`.

## Traceability

Every requirement id gets at least one case (`requirement_refs` with the exact recorded id) or an
`exclude_requirement` with the reason (no payment sandbox, needs printing...). A planning pass that
leaves requirements uncovered is followed by a gap-filling pass.

## Priority

- **P1**: money, data integrity, security/permissions, the main revenue flow, legal duties.
- **P2**: important secondary flows, validation that prevents bad data.
- **P3**: convenience, messages wording, rare paths.

## Writing a case

- Title: behaviour, not action ("A discount code applies only once per order").
- Preconditions: account/role, data needed (create it in the test, do not rely on existing data).
- Steps: user-level, numbered, one action each.
- Expected: observable and exact (value, message, status), traceable to a requirement.
- automate=false only when a browser cannot check it here (e-mail, PDF print, external payment).

## Scope document

In scope = features x levels you will cover; out of scope with a reason (no account, third-party,
destructive); risks in business terms; entry criteria (environment up, accounts work); exit
criteria (all P1 automated and passing or defects confirmed, no open blocker).
