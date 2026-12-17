---
name: exploratory-discovery
description: How to map a business web application with the browser tools - features, roles, flows, rules. Use in the discover and explore phases.
---

# Exploratory discovery

Goal: an application map a tester and a product owner both recognise. A feature is something a
user achieves ("place an order"), not a page ("/checkout").

## Tours (pick what fits)

- **Navigation tour**: every menu, header, footer and breadcrumb link; note dead ends and 404s.
- **Role tour**: repeat the navigation for each account role in its own session
  (`browser_open(..., session="<feature>-admin")`). What is visible, hidden, forbidden (403)?
- **Money / data tour**: anything that computes (totals, discounts, taxes, limits, counters).
  These are the highest-risk rules.
- **Lifecycle tour**: create -> view -> edit -> state change (approve, cancel) -> list/history.
- **Input tour**: each form field - required? format? range? what message on error? are values
  kept after a failed submit?
- **Interruption tour**: back button, refresh after submit, direct URL to a step, a second tab.

## Snapshot discipline

- Read the snapshot (`[ref=eN]`) before acting; refs are stale after any page change, every action
  returns a fresh snapshot.
- `browser_observations` after key actions: the XHR/fetch calls reveal the API and silent
  failures (4xx/5xx, console errors) that the UI hides.
- Screenshot only what you will cite as evidence.

## Recording

- `record_feature`: id (kebab-case), what it does for whom, entry URL, roles, business rules
  phrased so they can be tested ("Free courier delivery from 200.00 PLN, inclusive"), risk.
- Cite requirement ids (US-3, REQ-12) when documents are mounted; note rules found only in the UI
  ("observed") and rules in documents you could not see in the UI.
- `add_note`: facts later sessions need (login steps, seed data, quirks, slow screens).
- `record_coverage` for every area, including what you could not reach and why.
