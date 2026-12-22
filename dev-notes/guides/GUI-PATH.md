# GUI build path

Part of the dev-notes standard. How a web UI goes from the owner's idea to a hand-off without the owner being the first pair of eyes. Rules: [UI-STANDARD.md](UI-STANDARD.md). Tests: [TESTING.md](TESTING.md).

## Why

Without a path, the owner ends up as the UI standard, the browser test and the reviewer:
1. **No standard or brief before code,** so sense problems are born in the build and the same layout bug is written separately in several apps.
2. **Tests check class names, not what is on screen,** so a repeat of a fixed bug still passes.
3. **The browser pass is optional and runs in a clean browser,** while the owner uses a dirty one (old service worker, plain login, reused names, fast switches). Stale-bundle bugs recur.
4. **No independent sense reviewer,** and the hand-off sheet bloats.

## The path

```
Owner: the flow in broad strokes
   │
[1 BRIEF]    planner: 1 page from templates/UI-BRIEF.md: user job, priority per section,
   │          storyboard of 4-7 frames, 6 states, exact words
   ▼
Owner: "go" or a tweak (about 3 min; new pages and redesigns only, never a bug fix)
   │
[1b DESIGN]  (new pages and redesigns) a reviewer from another model family redlines the
   │          storyboard for reduction only: "what can go"
   ▼
[2 BUILD]    builder in a worktree, against UI-STANDARD; ships a flow test with it
   ▼
[3 MECH GATE] GUI tester, mandatory, headless, on a copy, on the build actually served:
   │          flows + ui-probe (scrollers, overflow, error in viewport, popup width, raw i18n keys,
   │          console / 5xx, design census, flowMetrics) + dirty-profile pass, all test widths and dark
   ▼
[4 SENSE GATE] critic from another model family, cold: screenshots + brief + UI-STANDARD, no code
   │          (SENSE-CRITIC.md: defect critic, then design + flow critic)
   ▼
[5 TRIAGE]   planner: rule breaks go back to step 2 (at most 2 rounds, no owner)
   ▼
Owner: human-review page, at most 3 cards, about 5 min, plus a flow GIF of 20 s or less
   └─ every correction the owner makes = one new UI-STANDARD rule + one test
```

| Role | Model class | Why |
|---|---|---|
| Brief, triage, root-cause debugging | strongest reasoning model | judgment, holds the whole picture |
| Build and its flow test | a mid-size coding model | routine code against a fixed brief |
| Mechanical gate | the GUI-tester agent | owns Playwright and the browser |
| Sense and design critic | a vision model from a different family | never saw the code; different blind spots |
| Reruns, lint, sheet-length check | a small fast model | mechanical |

**The owner's part:** approve tokens and one golden screen per app once ([GOLDEN-SCREENS.md](GOLDEN-SCREENS.md)); about 3 min per brief, 5 min per build, 10 min a week reading which corrections became rules.

## Rules of the path

- The GUI tester never works in the owner's active browser window. Playwright runs headless; a browser-driving agent only for a one-off repro in its own tab.
- Test widths are the owner's real display sizes, measured once (window, half screen, maximized, phone), plus dark. Record them in the project's notes.
- Frames sent to an outside critic hold no personal data, amounts or account data: use the seeded test library or mask the cells.
- Polish after the build is not a role: it is how layouts jump. Design happens on the storyboard, before the build.
- A green unit or e2e suite is not a gate 3 pass. Gate 3 clicks the changed screens like a person, including repeated toggles, at several widths.
