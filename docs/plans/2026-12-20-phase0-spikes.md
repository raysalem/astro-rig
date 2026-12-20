# Plan: Phase 0 hardware spikes

Goal: prove the three device links before any app code. Branch: `phase0-spikes`. Planner: Claude on the machine the devices plug into. Started 2026-12-20. Status: draft.

## Big picture
1. Project: astro-rig (see AGENTS.md, docs/DETAILS.md).
2. Task: first contact with the mount and camera; results decide the adapter design.
3. Touches: `spikes/`, docs/DETAILS.md (Gotchas), docs/ISSUES.md.
4. Nearby: none.
5. Risk: mount motion with no stop path; the camera SDK licence (owner must accept it himself).

## Code read
Navigation: text search (INDI source is C++). Filled before the plan is final.
- INDI `celestron_aux` (indi-3rdparty, `indi-celestronaux/`): AUX packet framing, device ids (AZM, ALT motor boards), get-position, goto, rate commands, version query.

## Subtasks
| # | Subtask | Files / symbols | Agent | Depends on | Status | Review |
|---|---|---|---|---|---|---|
| 1 | AUX packet encode/decode with unit tests from the INDI source (no hardware) | `spikes/aux.py`, `tests/test_aux.py` | dev agent | none | open | |
| 2 | Mount probe: connect 1.2.3.4:2000, read motor-board versions, read both axis positions, nudge each axis a few degrees at slow rate for 2 s, stop; log every byte | `spikes/mount_probe.py` | dev agent | 1 | open | |
| 3 | Hand control on the bus: repeat 2 with the NexStar+ hand control plugged in and out; record what changes | `spikes/mount_probe.py` | dev agent | 2 | open | |
| 4 | Camera probe: Sony Camera Remote SDK on Windows, list the A7R IV over USB, set JPEG S + 2 s, shoot, download, time each step | `spikes/camera_probe.*` | dev agent | owner downloads SDK | open | |
| 5 | Solve probe: run ASTAP on the downloaded frame (needs a night frame or a saved sample) | `spikes/solve_probe.py` | dev agent | 4 | open | |

## Decisions
- Spikes are throwaway scripts; findings go to docs/DETAILS.md Gotchas and the adapter design in the next plan.

## Review of the whole change
- 

## Open for the next dev
- Next plan: Phase 1 core (site+time, home, goto alt/az, shoot, solve, model fit).
