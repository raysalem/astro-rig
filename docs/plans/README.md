# plans: one file per task

Each task gets its own plan, named by date and slug (`2026-01-31-fix-login.md`), copied from `templates/PLAN.md` in the dev-notes repository. Its first lines carry the status: `draft`, `final`, `in progress`, `blocked (why)` or `done` with a date.

- Draft the plan from the notes before you open code. Read the code the draft names. Then finalize the plan. No code edits before it is final.
- One plan can split the work across several agents: one owner per subtask, and each agent edits only the Status of its own row. The planner writes the rest.
- A reviewer that did not write the change reviews each subtask before it is marked done. The reviewer edits nothing; the planner copies its verdict into the Review cell.
- Two tasks never share a plan file, so parallel work does not collide. Before you start, read the plans that are still open; if one names the files or symbols you need, talk to its owner first.
- Finished plans stay here: this folder is also the archive.
