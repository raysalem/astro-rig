# Plan: the queue follows its targets

Status: in progress 2026-12-26, branch `queue-tracking` = `target-queue` (0.10.2) + the laptop's `stack-photos` 04eddf6 (0.10.0: RAW,
following, calibration). Becomes 0.11.0.

```mermaid
flowchart LR
  A[Room on the disk?] --> B{Page open?} -- yes --> C[GoTo + centre] --> D[Following starts] --> E[Photos for the target's time] --> F[Following ends] --> A
  B -- no --> B
  E -- Skip --> F
  E -- STOP --> G[Everything ends, list kept]
  E -- limit or Sun --> F
  E -- other failure --> G
```

| # | Subtask | Files | Status |
|---|---|---|---|
| 1 | Merge, keeping both sides: RAW with `into`, `page_gone` with `set_page_open`, one set of reasons | `session/`, `web/` | done |
| 2 | `TargetQueue._follow_sky`, `_check_following`, `_end_following`; gates and disk check in `Session` | `session/queue.py`, `session/session.py`, `session/runs.py` | done |
| 3 | Page, README, DETAILS, TODO, version 0.11.0 | `web/static/`, docs | done |
| 4 | Tests of the join, all tests, simulator run in the browser | `tests/test_queue_following.py` | done |
| 5 | Review by somebody who did not write it | | attempt 1, 2026-12-26: changes needed (a following failure during a target's last photo was ignored). Fixed in 0.11.1. dev-notes-reviewer, attempt 2: pass |
| 6 | astro-id 1.1.3 (keeps photos that memory was missing for) and its `note` on the page, 0.11.2 | `session/stacking.py`, `vendor/astro-id` | done. Reviewed, attempt 3: pass (astro-id 447c0cf, astro-rig 650d8f8) |
| 7 | Pasted target lists and own objects, 0.12.0 | `session/targets.py`, `session/sky.py`, `pointing/objects.py`, `web/` | attempt 1: changes needed (input read silently wrong), fixed in 0.12.1; attempt 2: pass |
| 8 | The guide: steps, next button, time left; activity after "Mount:"; targets not done stay in view, 0.13.0 | `web/static/`, `session/calibration.py`, `session/runs.py` | attempt 1: changes needed ("stands still" said too early, a target that fails twice). Fixed in 0.13.1; attempt 2: one line left ("standing still" without a connection), fixed in 0.13.2, not reviewed or tested again. 0.13.3: the final picture is shown also when the page missed the run (older than the guide); attempt 3: changes needed (several runs missed at once), fixed in 0.13.4 |

The mount driver is not changed.
