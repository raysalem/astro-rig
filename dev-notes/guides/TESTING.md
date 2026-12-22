# Testing guide (every project, GUI or not)

Part of the dev-notes standard ([STANDARD.md](../STANDARD.md) 5.3). How an agent tests a change so the owner only judges. For web UIs also read [GUI-PATH.md](GUI-PATH.md) and [UI-STANDARD.md](UI-STANDARD.md).

## The rule

1. **The agent runs everything with an objective pass/fail:** HTTP codes, counts, stored state, files on disk, which element is visible, which image is shown, every step of a multi-click flow.
2. **The owner gets only judgment checks:** does it look right, is it the right picture, does the flow feel right. At most three, each one line with a screenshot or one URL and a recommended answer.
3. **A bug found by hand is not closed until an automated test reproduces it.** The test fails with the fix removed and passes with it restored, and the restore is confirmed.

## Ten test rules

1. **Regression test first.** Every bug, whoever finds it, gets a failing test before the fix. The test name carries the bug id.
2. **Owner decisions are acceptance tests.** Each decision gets an id, a date and a Given/When/Then test. No gate rule may contradict one.
3. **Assert what the page says,** not that an element exists. Use web-first text assertions (`toHaveText`). Counts must agree across the list, the status line, the rows and the disk. No two lines may contradict each other.
4. **Real-shape fixtures.** A fixture builder mirrors the shape of real data: nested folders, paired file types, junk files, export and phone subfolders, network-style paths, spaces and punctuation, a deep path, empty and single-file folders.
5. **Upgrade testing.** Keep data snapshots made by older builds and run the new build on them (stale lists, old settings, old caches).
6. **Lifecycle flows.** Reload mid-task and after it, server restart, switch back and forth, double click, cancel, run twice.
7. **Visual regression** on small components (below), at the test widths and dark.
8. **Every mode, by the project itself.** Each mode the app has (standalone, embedded, locked, unlocked) runs in the project's own gate.
9. **Isolation.** Test servers point every data path at scratch, never the live data. List the real folders before and after a run to prove nothing was written.
10. **Exploratory session before hand-off.** An agent clicks every control like a user, on the real-shape fixture with an old profile, and logs findings in a table (id, severity blocks / misleads / cosmetic, repro, what it said, what it should say, screenshot). Findings loop back to rule 1.

**Why these exist.** A build once passed every gate and review, then broke for its owner within minutes; an audit found dozens of defects the gates had missed. The causes: fixtures too clean, no state from older builds, checks that proved presence not meaning, a gate rule that overrode an owner decision, and one mode never run.

## Release gate

Green before the owner sees anything: all suites, including the ten rules, on the exact commit the owner will run, with a clean worktree and a version id that names it ([STANDARD.md](../STANDARD.md) 5.3). A reviewer that did not write the change has passed it. A second exploratory session found nothing that blocks or misleads.

## Hand-off

- Test builds run on a copy of the data, at one stable address the owner knows. Never a raw changing port or a long tokened URL, never their real data.
- First line: the version id read off the running build. Then where to open it and at most three judgment checks. No test sheet of mechanical rows.
- Talking to the owner: never ask them to approve something that only restates their own earlier answer; at most one question, with the recommended option first, in user terms (no card numbers, branch names or frame ids); when they say "you do it", do it.

## Four layers

| Layer | Tool | Catches | Share |
|---|---|---|---|
| 1. Unit / component | the language's runner (pytest, Vitest, `node:test`) | logic, validation, single components | most tests, under 2 min |
| 2. API workflow | an HTTP test client against a real temp database | multi-step state rules without a browser | about 15 % |
| 3. Browser flows | Playwright, Chromium, real local server, seeded database | long journeys, panel collisions, service-worker and cache bugs, layout, screenshots | 10-25 flows per app |
| 4. Exploratory | a browser-driving agent | live inspection of a reported bug | ad hoc; always ends in a layer 2 or 3 test |

**Why Playwright:** it controls service workers and the network from outside the page, gives a fresh isolated context per test, and keeps a trace (DOM before and after every step, network, console) that a person or an agent can open with `npx playwright show-trace`.

## Writing a browser flow

- **One spec file per user journey.** Each step in `test.step('3. Delete the item; group stays', ...)`, so a failure names the step.
- **Selectors:** `getByRole` / `getByLabel` / `getByText` first, `getByTestId` only for repeated rows. Never CSS class chains, XPath or framework internals.
- **No fixed sleeps.** `waitForTimeout` is banned (eslint-plugin-playwright). Use auto-retrying `expect(...)` and `waitForResponse`.
- **A shared fixture fails the test** on any `pageerror`, `console.error`, HTTP 5xx, or 4xx not in the test's allow list ([kit/ui-probe.helpers.ts](../kit/ui-probe.helpers.ts) `attachNetworkGate`), even when the screen looks fine.
- **Deterministic state:** copy a pre-built seed database (delete SQLite `-wal`/`-shm`) before each spec file, never seed through the UI or a slow pipeline; set `localStorage` with `addInitScript`; freeze the clock with `page.clock.install(...)` when the UI shows dates.
- **Keep service workers and caching on.** Turning them off hides stale-cache bugs.
- **Dirty-profile pass:** an old service worker, a plain login, reused names, fast view switches, and a race step (two quick requests; the latest must win, UI-STANDARD I15).
- **Thin helpers, no deep page-object classes.** One `helpers/actions.ts` for repeated setup; specs stay linear.
- Config: `trace: 'retain-on-failure'`, `video: 'retain-on-failure'`, `screenshot: 'only-on-failure'`.
- **Proving the right picture is shown:** import a solid red image, delete it, import a blue one under the same name; assert the `<img>` `src` changed and a canvas pixel sample is blue.

## Judgment checks for the owner

- In a flow, call `captureForHuman(page, 'id', 'one-line question')` at the moments that need eyes ([kit/human-review-reporter.ts](../kit/human-review-reporter.ts)).
- The reporter writes `test-results/human-review.html`: each screenshot beside its question, three cards by default.
- The test sheet ([templates/TESTING.md](../templates/TESTING.md)) then holds a link to that page and at most three live checks. Nothing mechanical.

## Debugging a failing flow

1. Open the trace and find the failing `test.step`.
2. Compare the DOM before and after that step; check network and console.
3. Reproduce at the lowest layer that shows it, usually layer 2, and write that test first.
4. Then the debug record ([STANDARD.md](../STANDARD.md) 5.1), with fast reproduction.

**When the owner hits a strange state by hand (optional, about 80 lines per app):** the client keeps a ring buffer of the last 50 events (clicks by role or label, route changes, HTTP method and status, console errors); a "Dump debug state" menu item or shortcut saves it with `localStorage` to a file; the agent turns the dump into a failing test. Hosted session-replay stacks are overkill for local apps.

## Visual regression

- Only `expect(locator).toHaveScreenshot()` on small components (a side panel, a toolbar), with dates, version ids and animations masked. Never full-page or scrolling grids.
- No paid services.
- Font rendering differs between Windows and Linux: pin baselines to one OS, or compare before and after inside the test.

## Per-app layout

```text
e2e/
  playwright.config.ts          Chromium, service worker allowed, trace/video on failure, HTML + JSON reporters
  fixtures.ts                   console / pageerror / 5xx gate + seed reset
  helpers/seed.ts               copy the seed database into place (under 100 ms)
  helpers/actions.ts            5-10 shared steps
  helpers/human-review-reporter.ts   from kit/
  helpers/ui-probe.helpers.ts        from kit/
  flows/NN-<journey>.spec.ts
```

CI (GitHub Actions, Windows and Linux): cache the Playwright browsers, start the server on the seed database, run `npx playwright test`, upload `test-results/` and `playwright-report/` with `if: always()`. Every new app starts with `e2e/` from day one. In someone else's project, keep it out of their default test command until they agree.

## Five mistakes

1. Using the owner as a mechanical assertion runner.
2. Turning off service workers or caching in end-to-end tests.
3. Deep page-object hierarchies that agents misread.
4. Full-page pixel snapshots of dynamic grids.
5. Seeding test state through the UI or a full processing pipeline.
