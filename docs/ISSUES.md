# Issues

| Id | Title | Status | Tracker |
|---|---|---|---|
| I-1 | Camera probe: second shot never fires (AF on) | fixed 2026-12-20 | none |

Each issue gets a section that follows the 7 debugging steps; copy the shape from `dev-notes/templates/ISSUES.md`.

## I-1 Camera probe: second shot never fires (AF on)
1. Triage: `spikes/camera_probe.py --shoot` on the A7R IV: the first run shot and downloaded; the second run waited 35 s and reported no image (0xD215 stayed 0).
2. Narrow + delta: last good = run 1 (12aa181, 21:11); first bad = run 2 (same code, 21:13). Code unchanged; the log of run 2 shows connect OK and all four ControlDevice packets (0xD2C1/0xD2C2 press and release) answered 0x2001, so the camera took the commands and did not expose. Changed between runs: only the scene/focus state.
3. Brief: the probe held the shutter 0.2 s; with AF on, the body only releases once focus locks. Details: logs `captures/camera-20261220-211103.log` (good) and `camera-20261220-211322.log` (bad), not committed.
4. Hypotheses:

| H | Cause | Test | Result |
|---|---|---|---|
| H1 | AF does not lock within the 0.2 s hold, so the body never fires | hold until 0xD213 (focus found) = 2/3, up to 1.5 s, as libgphoto2 does | confirmed: focus found after 0.97-1.05 s, 3 of 3 shots |
| H2 | An old image in camera RAM blocks the next shot | read 0xD215 before the shot | ruled out: 0xD215 = 0 before run 2 |
| H3 | The priority/connect sequence must not be repeated per run | run 2 repeated it with all responses 0x2001 | ruled out by runs 3-5, which repeat it and work |

5. Iterate: added the focus wait (manual focus skips it) and a hint in the error when AF never locks.
6. Review: in manual focus (the sky setting) the wait is skipped, so night shots keep a 0.2 s trigger; with AF on a featureless sky the error now says to use manual focus. Side effect: AF shots take about 1 s longer to trigger. Not yet tested: a manual-focus shot.
7. Verify: three runs at 21:14-21:15: DSC00002-4 shot and downloaded, focus found 0.97-1.05 s, ready 1.19-1.23 s, download 0.61-0.66 s. Fixed in 14d4dcc.
