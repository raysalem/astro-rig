# Plan: next round at the scope

Goal: the same night as 2026-12-22, faster, with RAW, and from the page instead of scripts. Branch: `field-20261222`. Planner: Claude (laptop). Started 2026-12-22. Status: subtask 1 built; the rest is a draft.

## What the first real night showed
Celestron NexStar SE through the hand control, Sony A7R IV, 24-70 mm lens; the base was not level.
- Four solved points, up to 21 degrees apart, agreed to 0.10 degrees rms. The target was then 0.17 degrees from the centre of the check photo.
- Held single-axis moves of up to 54 degrees worked, every stop was confirmed. GoTo and diagonals have still not run on the real mount.
- 30 frames of 2 s at 70 mm aligned on about 800 stars each, 0.34 px rms.
- The motor boards stopped answering at the start and came back after the owner worked on the mount. The likely cause is power or the hand control's plug; not confirmed.

## Subtasks
| # | Subtask | Where | Status |
|---|---|---|---|
| 1 | Manual focus was not set: the body reports values that are not its own just after the connection | `camera/sony.py` | built and reviewed; the reviewer asked for stronger tests and a refusal while the body is still starting, both done; check on the real body next time |
| 2 | Speed: measure, then remove the waits below | camera menu, `session/`, `mount/` | later (owner: first working, then faster) |
| 3 | RAW: fetch it, save it next to the JPEG, stack from it | `camera/sony.py`, session, astro-id's stacking | next round uses RAW (owner) |
| 4 | Alignment on the real mount without the 30 degree rule: accept a smaller spread, and say that it holds only near the points | `pointing/model.py`, `session/compose.py` | open topic: keep testing it each night, decide from the results (owner, 2026-12-22) |
| 5 | Focus once on stars, then lock manual focus before a run | `session/runs.py` | draft |
| 6 | Following the sky, for exposures longer than about 2 s at 70 mm | `mount/`, `pointing/` | draft |
| 7 | Other cameras and mounts | adapters only | long-term goal (owner, 2026-12-22); for now what we have |

## Alignment: open topic, what to test each night
The owner keeps this open (2026-12-22). Known so far: four points gave 0.10 degrees among themselves; a fifth photo, 13 degrees of mount azimuth past the last of them, was 0.35 degrees from the prediction.
- Site, time and date: a constant error does no harm to pointing, a change after the alignment does (`docs/DETAILS.md`, Gotchas). To do: warn on the page when the PC clock jumps during a session.
- How many points, and how far apart, for a miss under 0.2 degrees; does a fifth or sixth point help.
- How the error grows away from the points, and over an hour.
- Base level against not level, and the mount switched on with the camera level against pointing up.

## Speed, for later: where the time went
Not before the whole evening works from the page. Then one row at a time, each measured before and after.

| Part | Measured | Idea | Expected |
|---|---|---|---|
| One 2 s photo | 7.45 s from file to file | The camera may take a dark frame after each exposure of 1 s or more (menu: Long Exposure NR). Not checked. Switch it off and measure | about 2 s less per photo if it is on |
| Same | the 0.6 s download and 1.7 s ready time of 2026-12-21 explain only about 4.5 s | time each step in `shoot()` and in the session (status reads, preview of a 61 MP photo) | not known yet |
| Altitude moves | 64 degrees of medium moves took 259 s (0.25 deg/s) | fast runs at 1.85 deg/s: fast first, medium for the last degree | about 1 min instead of 4 |
| Both axes | one after the other | diagonal moves or GoTo, after their first test on the real mount | the shorter move costs nothing |
| Alignment photos | size L, 15 MB | size S | a few seconds per point |
| Solving | 7 to 19 s when it works, 25 to 43 s when it fails | solve while the mount moves; start from the expected position; mask trees, roof and Moon (astro-id) | no waiting between points |

## Other cameras and mounts
The session talks to `CameraPort` and `MountPort` (`session/ports.py`) and knows no maker; `tests/test_layers.py` keeps it so. Rules until a second device comes:
- What one body or mount does strangely is solved inside its adapter, as in subtask 1.
- `session/compose.py` is the one place that names Sony and Celestron. A second device needs a choice there, and nothing else in the session.
- RAW goes into the port as "the files of one shot", not as a Sony file type.

## Order next time
1. Before dark: subtask 1 on the real body; one RAW fetched, saved and opened.
2. Diagonals on slow, then a 5 degree GoTo, with the owner at the power switch.
3. Alignment from the page, then 30 RAW frames of one object.
