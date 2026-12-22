# UI brief: <feature>

One page, written by the planner before code for any new page, panel or layout change (not for a bug fix). Keep it beside the plan in `docs/plans/` or in the project's private notes. The owner reads it (about 3 min) and says "go" or tweaks it. The builder codes against `dev-notes/guides/UI-STANDARD.md`; the path is `dev-notes/guides/GUI-PATH.md`.

Date: <YYYY-MM-DD>  ·  App and test address: <app, URL>

## 1. User job
One sentence: who, what they want done, in what situation.

## 2. Priority table
Rank every section. P1 is visible without scrolling at the smallest desktop test width. P3 and P4 are folded.

| Rank | Section | Why it ranks here | Where / how shown |
|---|---|---|---|
| P1 | | | |
| P2 | | | |
| P3 | | | folded |
| P4 | | | folded, bottom |

## 3. Polish tier, density, storyboard
**Polish tier:** Marketable / Clean (see UI-STANDARD "Polish tiers").  **Density:** comfortable / compact (UI rule D10).  **Step budget for the main task:** <n> (default 3).

Storyboard: 4 to 7 frames, in order (for example entry, trigger, busy, result, error/recovery). The GUI tester captures exactly these frames at these names; the design + flow critic judges consecutive pairs.

| # | Frame name | What the user just did | What changed on screen | The one next action (primary action) | Step budget |
|---|---|---|---|---|---|
| 1 | | (opened the page) | | | 0 |
| 2 | | | | | |
| 3 | | | | | |
| 4 | | | | | |

Frame 1 wireframe (ASCII). The primary action is marked `[*...*]`; there is only one.
```text
+------------------------------+
| title            [version]   |
| status: what is loaded       |
|------------------------------|
| P1 ...            [* Next *] |
| P2 ...                       |
| > P3 (folded)                |
+------------------------------+
```
Add a second sketch for 390 px wide if the order changes. Later frames: one line each is enough (previous frame plus one change).

## 4. States
Each row says what is on screen and what the user can do.

| State | On screen | User can |
|---|---|---|
| Empty (first open, nothing loaded) | | |
| Loaded | | |
| Dirty (unsaved edits) | | |
| Busy (slow call, 1.5 s+) | | |
| Error, in view | | |
| Reopen / reload (panel closed and opened, F5, service-worker update) | | |

## 5. Wording list
Exact words on screen. No internal terms.

| Concept | Word on screen | Never say |
|---|---|---|

## 6. Acceptance checks
Each maps to a UI-STANDARD rule and a ui-probe check or a flow step. The owner sees none of these.

| # | Check | Rule | How checked |
|---|---|---|---|
| 1 | One vertical scroller per pane | I2 | `expectCleanUI` scrollers |
| 2 | No horizontal scroll at every test width | I3 | `expectCleanUI` horizontalOverflow |
| 3 | Error shows inside the viewport | I7, U14 | `expectCleanUI` offscreenAlerts |
| 4 | Hover/dialog no wider than limit | I4, U5 | `expectCleanUI` wideFloating |
| 5 | Hidden things are hidden | I1 | `expectCleanUI` hiddenButVisible |
| 6 | No raw i18n keys | I5, U18 | `expectCleanUI` rawI18nKeys |
| 7 | Status line says what is loaded; next-step copy in empty, error and post-action states | U7 | flow step + screenshot |
| 8 | Reload and reopen keep what is loaded | I9 | dirty-profile pass |
| 9 | Storyboard: steps within budget, ack within 150 ms, CLS under 0.05, no blank region over 300 ms | F1, F4, F5 | `flowMetrics` |
| 10 | One filled primary button, spacing and type on scale, no raw tech terms, nothing truncated | D1, D2, D6, D11, D12 | `expectCleanUI` census |
| 11 | (feature specific) | | |

## 7. The owner's judgment items (at most 3)
Only taste calls the machine cannot make. Each has a screenshot and a recommended answer.
