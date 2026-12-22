# guides: how we test and build, shared by every project

Vendored into each adopting repo as `dev-notes/guides/`. The standard ([STANDARD.md](../STANDARD.md)) says what must happen; these say how.

| Guide | Read before |
|---|---|
| [TESTING.md](TESTING.md) | any test or hand-off: the rule, ten test rules, release gate, four layers, browser flows, judgment checks |
| [GUI-PATH.md](GUI-PATH.md) | a new page, panel or redesign: brief, build, mechanical gate, sense gate, triage |
| [UI-STANDARD.md](UI-STANDARD.md) | building or reviewing any UI: sense rules U, invariants I, design D, flow F |
| [SENSE-CRITIC.md](SENSE-CRITIC.md) | gate 4: the two critic prompts and triage |
| [GOLDEN-SCREENS.md](GOLDEN-SCREENS.md) | picking an app's visual bar |
| [LESSONS.md](LESSONS.md) | planning any feature and any hand-off: lessons L1-L17 (purpose first, one term one meaning, data scope, hand-off, the owner) |

Code for these guides lives in [kit/](../kit/README.md); the UI brief is [templates/UI-BRIEF.md](../templates/UI-BRIEF.md).

- A project keeps its own specifics (measured widths, golden screens, rule proposals, run results) in its own notes, never here.
- Change a guide only in this repo, as a release; projects pick it up with `adopt.py update`.
