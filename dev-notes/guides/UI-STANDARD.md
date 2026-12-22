# UI standard (every web UI)

Part of [GUI-PATH.md](GUI-PATH.md). Read by the builder, the GUI tester and the critic ([SENSE-CRITIC.md](SENSE-CRITIC.md)). Each rule came from a real correction by an owner or a bug a gate missed. **Rule numbers are stable:** never renumber; strike through and amend with a date instead. Projects cite them (U7, I15, D6, F2) in briefs, tests and findings.

**Viewports.** Test at the owner's real display sizes, measured once and recorded in the project's notes: their usual window, half screen, maximized (on a wide screen check nothing stretches edge to edge), a 390x844 phone, plus dark where the app has it. Where no measurement exists: 1180x880, 1480x1100, 2950x1100, 390x844.

## Design direction

Restraint, not emptiness: dense, quiet, aligned; progressive disclosure for configuration, never for active state or decision data. Show operational truth quietly.

**Polish tiers** (each brief names one)
- **Marketable:** public tools and anything a customer sees. Full C and D rules.
- **Clean:** internal tools and surfaces inside someone else's design. In someone else's project, reduce and order only; do not restyle.
- Embedded panels inherit the host's tokens (alias the names in [kit/tokens.css](../kit/tokens.css) to host variables), never a separate theme.

## A. Sense rules

| # | Rule |
|---|---|
| U1 | Every panel has one priority. Rank its sections P1-P4; P1 is visible without scrolling. |
| U2 | Fold the low-rank sections toward the bottom or behind a control. |
| U3 | Clutter is a defect. Empty space and crowding both count. |
| U4 | One name per concept, the same word everywhere; different kinds of a thing are never mixed in one list. |
| U5 | A hover card is never wider than the thing it describes. |
| U6 | In a hover card, values are one line per kind, with a `+N` chip for the rest. |
| U7 | A status line says what is loaded. Next-step copy appears only in empty, error and post-action states; normal states rely on position, contrast and clear labels, not narration. (Amended 2026-11-21.) |
| U8 | An empty state says why it is empty and the next action. Never a blank list. |
| U9 | No dead control. If it cannot act, it is disabled and says why on hover or beside it. |
| U10 | A control that applies to the current mode is always visible (selection bar close, undo). |
| U11 | Opening a panel loads nothing big by itself. The user picks what to load. |
| U12 | The version id is visible on every page ([STANDARD.md](../STANDARD.md) 5.3). |
| U13 | The same page reads the same wide and narrow. Same order, nothing lost. |
| U14 | An error appears inside the viewport, next to what failed. |
| U15 | Feedback stays long enough to read and act on (undo bar, toast). |
| U16 | Layout does not move on its own: no shaking, no jump when a scrollbar appears. |
| U17 | An update never wipes unsaved work. Warn first or defer. |
| U18 | Internal terms never reach the screen (ids, i18n keys, field names). Use the brief's wording list. |
| U19 | "Nothing found" is never shown while the first page is still loading; loading has its own state (skeleton, D15). |
| U20 | A preview says exactly what the action will do: if a dry run says "2 keep theirs", the write keeps them. |
| U21 | "Not set" is never shown as "OK": a setting the user has not made says "not set", not a default that reads as confirmed. |
| U22 | A feature hidden by a permission (locked edition, role) says so where it would be, with how to unlock. Extends U9. |
| U23 | Bad input never discards good state: input that fails validation shows the error and keeps what was there. Extends U17. |
| U24 | A label that names a place says which kind (postal city or jurisdiction); a value that seems to contradict the active filter is explained. |

## B. Invariants (machine-checked by [kit/ui-probe.js](../kit/ui-probe.js))

| # | Invariant |
|---|---|
| I1 | Root CSS has `[hidden]{display:none!important}`. A flex or grid rule must not beat the `hidden` attribute. (This bug was written separately in three apps.) |
| I2 | At most one vertical scroller per pane. |
| I3 | No horizontal page scroll at any test width. |
| I4 | Floating cards (tooltip, dialog, menu, popover) are capped to the viewport and to the anchor width. |
| I5 | No raw i18n keys on screen (`a.b.c`). |
| I6 | No `console.error`, `pageerror` or HTTP 5xx during a flow. |
| I7 | Alerts and error banners are inside the viewport when shown. `toBeVisible()` alone is not enough. |
| I8 | A route or view switch at once flushes everything that describes the old view: rows, title, counts, notices, empty state. No flash of the previous view. (Amended 2026-11-22.) |
| I9 | State survives reload and panel close + reopen. After a server restart it is enough to offer the last item at the top of the list, one click to reopen. |
| I10 | The page works after a service-worker update and from a previous build's cache. |
| I11 | An image URL is keyed by path + revision, so a reused name shows the new picture. |
| I12 | Table headers line up with their columns. |
| I13 | A plain login (no unlock, no stored state) sees the same data as the unlocked one, or is told why not. |
| I14 | All the above hold at every test width (Viewports) and in dark. |
| I15 | The latest request wins: a view filled by an async fetch ignores or cancels a response that is not for the latest request, and shows busy or a skeleton while pending. Only a race step in the dirty-profile pass catches this. |
| I16 | One query per screen: sort, page and export reuse the query of the results on screen, never the edited form; map, table, count and export describe the same query. |
| I17 | First paint is mode-neutral: a page serving more than one mode shows a neutral shell until it knows the mode, never the other mode's wording first. |
| I18 | Per-item fields reset when the item changes: inputs that belong to the loaded item are cleared or set to the new item's default on every load. |

## C. Design language (D1-D16)

[P] = checked by ui-probe (never reaches the owner). [C] = checked by the design + flow critic. Own apps import [kit/tokens.css](../kit/tokens.css) so D1-D5 and D13 hold by construction. A golden screen per app ([GOLDEN-SCREENS.md](GOLDEN-SCREENS.md)) is the visual bar.

| # | Rule | Check |
|---|---|---|
| D1 | Spacing only from 4, 8, 12, 16, 24, 32, 48. Space inside a group is smaller than between groups. Outer pane padding 16 or more. | [P] |
| D2 | At most 4 text sizes per screen (12, 14, 16, 20; one 28 for a headline number). Body 14 or more; 12 only for captions. | [P] |
| D3 | Two weights (400, 600). Hierarchy by size, weight and grey, not ALL CAPS or colour. Caps only for labels of 2 words or fewer. | [P], [C] |
| D4 | One accent colour, for the primary action, selection and focus only. Red, amber, green are status only. | [P], [C] |
| D5 | At most 3 neutral surface levels (canvas, pane, popover), separated by small lightness shifts or a 1 px hairline. Radius 6, one shadow level (floating things only). No nested heavy boxes. | [C] |
| D6 | Exactly one filled primary button per view. Everything else is outline or text. | [P] |
| D7 | Text contrast 4.5:1 or more (large text and icons 3:1), light and dark. | [P] |
| D8 | On a maximized wide screen content does not stretch into unreadable lines: max-width (prose about 70 characters) or columns. Left edges in a pane share at most 3 x-positions. Numbers right-aligned with tabular digits. | [P], [C] |
| D9 | At most 5 top-level controls per toolbar or filter row; rare ones behind More or Filters. Fold by measured use, never hide a control used daily. | [P] |
| D10 | Two densities: comfortable (36 px controls, 40 px rows) and compact (28, 32). Tables may be compact; forms comfortable. Hit targets 44 px on phone. One per brief. | [P] |
| D11 | Human words: no raw column or table names, types, network paths or missing units; sentence case. Monospace only for ids, coordinates, code. Buttons are verb + noun, 3 words or fewer. | [P], [C] |
| D12 | Nothing truncated without a way to read it in full; no mid-word wrap in buttons or tabs. A chip holding a long value truncates inside its container, never past the pane edge. One icon set and stroke weight; an icon without text has a tooltip and aria-label; no emoji as icons. | [P], [C] |
| D13 | Motion 150-200 ms ease-out, only to show where something came from, on transform or opacity. Honours reduced-motion. No bounce. | [P] |
| D14 | Quiet utility chrome: version id, totals and diagnostics stay low-contrast at pane edges and never compete with P1 content. | [C] |
| D15 | Every empty region has one calm block: a one-line reason and one action. A wait over 300 ms shows a skeleton of the final shape, not a spinner in a blank box. | [P], [C] |
| D16 | Selection is not hover: a selected row has a distinct, persistent mark (accent edge), never the hover tint alone. | [P] |

## D. Flow (F1-F8)

**Flow:** intent to result without searching, blank waits, lost place or surprise; each frame is the previous plus one change, and the eye lands on the next action.

| # | Rule | Signal |
|---|---|---|
| F1 | Steps to goal are within the brief's budget (default 3 actions for the main task, text entry excluded). | [P] click + field count |
| F2 | Every frame has one visually dominant next action, and it is the brief's. | [C] the critic names it blind; it must match |
| F3 | No dead end: every state, including empty and error, has a forward action and a way back. | [C], [P] |
| F4 | Continuity: after an action at least 70 % of the previous frame stays put, and the change appears next to where the user acted. CLS under 0.05. | [P] |
| F5 | Ack (pressed or busy state) within 150 ms; content or skeleton within 1 s; no blank region over 300 ms. | [P] |
| F6 | Place is kept: scroll, selection, filters and focus survive drawer, back and reload. | [P] |
| F7 | The result of an action is on screen without scrolling. | [P] |
| F8 | Keyboard carries the main task: Enter runs, Esc closes, tab order follows reading order. | [P] |

## How rules are added

- Every correction the owner makes becomes one numbered rule here plus one test.
- A project session never edits this file directly. It writes a proposal (rule text, one line of evidence, how to check it) in its own notes; the maintainer merges proposals into the next release and assigns the next free number (U25, I19, D17, F9).
