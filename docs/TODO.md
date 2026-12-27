# TODO

- [x] Tracking in the queue: merged from the laptop's `stack-photos` and joined (0.11.0, docs/plans/2026-12-26-queue-follows.md).
- [ ] The submodule points at astro-id 1.1.3 on its branch `raw-verify`. Merge that branch into astro-id's main before this one goes to main here.
- [ ] On the real mount, under real stars: calibration from the page, a whole alignment, following a star, then a queue of two short targets.
- [ ] Measure how far a target drifts in an hour of following. If it matters, centre it again between photos.

Phases (see docs/DETAILS.md for the workflow):
- Phase 0: hardware spikes (docs/plans/2026-12-20-phase0-spikes.md).
- Phase 1: core CLI: site+time, home, goto alt/az, shoot, solve, fit the pointing model. Exit: solve-and-sync points within 1 deg.
- Phase 2: sky check: 5-shot survey and clear/blocked mask, under 5 min.
- Phase 3: sequence + live stack, viewable from a phone.
- Phase 4: object picker: Stellarium telescope-protocol stopgap, then a browser picker (Aladin Lite or Stellarium Web Engine) with the mask overlaid.
- Phase 5: generic adapters (ASCOM Alpaca, INDI, gphoto2) tested against simulators.
- [ ] Queue: change the minutes and exposure of a waiting target in its row; say whether it will still be high enough at its turn.
- [ ] Night mode: stronger lines, larger targets for cold fingers on a laptop. Camera: fold white balance, focus, quality and image size away.
