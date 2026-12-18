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
