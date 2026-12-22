# kit: test and UI code shared by every project

Vendored into each adopting repo as `dev-notes/kit/`. Copy what you need into the repo's `e2e/helpers/`; do not edit the vendored copy. Guides: [guides/TESTING.md](../guides/TESTING.md), [guides/UI-STANDARD.md](../guides/UI-STANDARD.md).

| File | What | Rules |
|---|---|---|
| [tokens.css](tokens.css) | Design tokens: spacing, type, colour, density, motion. Own apps import it; embedded panels alias the names to host variables | D1-D5, D10, D13 |
| [ui-probe.js](ui-probe.js) | Framework-free probe run in the page: scrollers, overflow, floating width, hidden-but-visible, raw i18n keys, off-screen alerts, design census | I1-I7, D1-D16 |
| [ui-probe.helpers.ts](ui-probe.helpers.ts) | Playwright helpers: `expectCleanUI(page)`, `attachNetworkGate`, `flowMetrics` (CLS, click-to-ack, blank ratio), the dirty-profile pass | I6, I15, F4, F5 |
| [human-review-reporter.ts](human-review-reporter.ts) | Playwright reporter and `captureForHuman(page, id, question)`: writes `test-results/human-review.html`, at most 3 cards for the owner | TESTING "Judgment checks" |

- Exclude `dev-notes/` from the repo's linters and type checkers (eslint, tsc): the kit is copied from, not compiled in place.
- Depends on: `@playwright/test` (the TypeScript files). `ui-probe.js` has no dependencies.
- Gaps: no automated tests in this repo for the kit; it was self-tested on planted-fault pages when written.
