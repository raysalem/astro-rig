# TODO

- [x] Tracking in the queue: merged from the laptop's `stack-photos` and joined (0.11.0, docs/plans/2026-12-26-queue-follows.md).
- [ ] The submodule points at astro-id 1.1.3 on its branch `raw-verify`. Merge that branch into astro-id's main before this one goes to main here.
- [ ] On the real mount, under real stars: calibration from the page, a whole alignment, following a star, then a queue of two short targets.
- [ ] One **Setup** button that leads through all steps in plain words, one at a time: connect, level, calibrate, site and time, focus, align (owner, 2026-12-26: the page is not intuitive). Always show the next step, and why a button is off, as text and not only as a tooltip.
- [ ] Mount and camera attached as one setup: calibrate with the camera on. Today it has to be unplugged, because those moves skip the Sun check; with the camera on they need it.
- [ ] Site without typing: "Use this laptop's location" (Windows location service, accurate to about 100 m on the first try), saved by itself; or pick the place on a map (Google Maps or another). A map needs the internet, so the last site and typing must go on working without it.
- [ ] Measure how far a target drifts in an hour of following. If it matters, centre it again between photos.

Phases (see docs/DETAILS.md for the workflow):
- Phase 0: hardware spikes (docs/plans/2026-12-20-phase0-spikes.md).
- Phase 1: core CLI: site+time, home, goto alt/az, shoot, solve, fit the pointing model. Exit: solve-and-sync points within 1 deg.
- Phase 2: sky check: 5-shot survey and clear/blocked mask, under 5 min.
- Phase 3: sequence + live stack, viewable from a phone.
- Phase 4: object picker: Stellarium telescope-protocol stopgap, then a browser picker (Aladin Lite or Stellarium Web Engine) with the mask overlaid.
- Phase 5: generic adapters (ASCOM Alpaca, INDI, gphoto2) tested against simulators.
