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
- **Outside-the-screen tour**: what the flow sends or produces: e-mails (`mail_list`, `mail_read`),
  documents (`browser_download`: CSV/PDF text), API state (`browser_fetch` with the session's
  cookies). Compare their values with the screen.
- **Accessibility tour**: `browser_a11y` on each key screen and its error state (submit an empty
  form first); serious/critical violations on a main path are defects (`category=accessibility`).
- **Mobile tour** (when the application names a device): `browser_device(session="<feature>-mobile",
  device=...)`, then the main path: can every step be reached and tapped, is anything cut off?
- **Journey tour**: follow one business object across features and roles (customer orders ->
  admin sees and cancels -> customer sees the new status).

## Snapshot discipline

- Read the snapshot (`[ref=eN]`) before acting; refs are stale after any page change, every action
  returns a fresh snapshot.
- `browser_observations` after key actions: the XHR/fetch calls reveal the API and silent
  failures (4xx/5xx, console errors) that the UI hides.
- Screenshot only what you will cite as evidence.

## Recording

- Requirements first (discover, documents mounted): `record_requirement` per acceptance criterion
  (`US-3.1`, `US-3.2`); later records cite these exact ids.
- `record_feature`: id (kebab-case), what it does for whom, entry URL, roles, business rules
  phrased so they can be tested ("Free courier delivery from 200.00 PLN, inclusive"), risk.
- Prefix each business rule with its source: `[US-3.2]`, `[observed]` or `[inferred]`; note rules
  in documents you could not see in the UI.
- `ask_question` when the documents are silent or ambiguous on something that matters (rounding,
  limits, who may do what): question, what you saw, the assumption tests will use, the impact.
- `add_note`: facts later sessions need (login steps, seed data, quirks, slow screens).
- `record_coverage` for every area, including what you could not reach and why.
