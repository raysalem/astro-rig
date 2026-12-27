# TODO

- [x] Tracking in the queue: merged from the laptop's `stack-photos` and joined (0.11.0, docs/plans/2026-12-26-queue-follows.md).
- [ ] The submodule points at astro-id 1.1.3 on its branch `raw-verify`. Merge that branch into astro-id's main before this one goes to main here.
- [ ] On the real mount, under real stars: calibration from the page, a whole alignment, following a star, then a queue of two short targets.
- [ ] One **Setup** button that leads through all steps in plain words, one at a time: connect, level, calibrate, site and time, focus, align (owner, 2026-12-26: the page is not intuitive). Always show the next step, and why a button is off, as text and not only as a tooltip.
- [ ] Mount and camera attached as one setup: calibrate with the camera on. Today it has to be unplugged, because those moves skip the Sun check; with the camera on they need it.
- [ ] Site without typing: "Use this laptop's location" (Windows location service, accurate to about 100 m on the first try), saved by itself; or pick the place on a map (Google Maps or another). A map needs the internet, so the last site and typing must go on working without it.
- [ ] Alignment that knows the lens (owner, 2026-12-26). `ALIGN_LOW` is fixed at 30 degrees, but a 20 mm lens sees 84 x 62 degrees, so the lower part of the frame is ground, trees and houses. Take the lowest height from the focal length and from how the camera is turned (upright or not), and point higher with wide lenses, while the points stay far enough apart for the fit.
- [ ] Alignment does not wait for solving (owner, 2026-12-26): take the photo, move on to the next point at once whatever comes of it, and solve meanwhile. At the end use what was solved, and take extra points only if there are too few. A failed point must not stop the run and ask.
- [ ] Alignment starts straight up, where there is the most sky and the least house, tree and haze, then goes on to points chosen for the lens and for the object that is wanted (owner, 2026-12-26). To solve: the mount stops at 80 degrees, and a photo straight up says little about the direction (azimuth), so lower points are still needed.
- [ ] The alignment pattern is shown before it starts and can be changed (owner, 2026-12-26). Default: straight up (as far as the mount goes), then four directions 90 degrees apart (N, E, S, W once north is known), tilted up by an angle taken from the lens. Settings: number of points, tilt, directions to leave out (house, trees). Slightly different tilts per direction, because equal ones pin the model down less well. Today: five points 72 degrees apart, 39 to 73 degrees up, not shown and fixed in the code (`pointing.choose_points`, `ALIGN_LOW`, `ALIGN_HIGH`).
- [ ] Notice that the camera does not look the way the tube does. First night with 0.12.1: judged from the pictures, the camera pointed lower the higher the mount went (about 12 degrees up at mount altitude 73). `sky_to_mount` has no solution within the limits for that. Compare the first solved photo with the mount's altitude and say it in plain words, before four more photos are taken.
- [ ] Remember the location (owner, 2026-12-26). The site is kept in the data folder, but the time has to be confirmed after every start: show the remembered site with one "Still here" button, and keep a list of named places.
- [ ] Remember how far the cable is turned and where the mount stood, also after a restart, and offer "Turn back": today the count starts at zero again, so somebody has to unwind the mount by hand first. After a power cut it cannot be known, and the page must say so.
- [ ] Measure how far a target drifts in an hour of following. If it matters, centre it again between photos.

Phases (see docs/DETAILS.md for the workflow):
- Phase 0: hardware spikes (docs/plans/2026-12-20-phase0-spikes.md).
- Phase 1: core CLI: site+time, home, goto alt/az, shoot, solve, fit the pointing model. Exit: solve-and-sync points within 1 deg.
- Phase 2: sky check: 5-shot survey and clear/blocked mask, under 5 min.
- Phase 3: sequence + live stack, viewable from a phone.
- Phase 4: object picker: Stellarium telescope-protocol stopgap, then a browser picker (Aladin Lite or Stellarium Web Engine) with the mask overlaid.
- Phase 5: generic adapters (ASCOM Alpaca, INDI, gphoto2) tested against simulators.
