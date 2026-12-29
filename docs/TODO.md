# TODO

- [x] Tracking in the queue: merged from the laptop's `stack-photos` and joined (0.11.0, docs/plans/2026-12-26-queue-follows.md).
- [ ] The submodule points at astro-id 1.1.3 on its branch `raw-verify`. Merge that branch into astro-id's main before this one goes to main here.
- [ ] On the real mount, under real stars: calibration from the page, a whole alignment, following a star, then a queue of two short targets.
- [ ] One **Setup** button that leads through all steps in plain words, one at a time: connect, level, calibrate, site and time, focus, align (owner, 2026-12-26: the page is not intuitive). Always show the next step, and why a button is off, as text and not only as a tooltip.
- [ ] Site without typing: "Use this laptop's location" (Windows location service, accurate to about 100 m on the first try), saved by itself; or pick the place on a map (Google Maps or another). A map needs the internet, so the last site and typing must go on working without it.
- [ ] Alignment that knows the lens (owner, 2026-12-26). `ALIGN_LOW` is fixed at 30 degrees, but a 20 mm lens sees 84 x 62 degrees, so the lower part of the frame is ground, trees and houses. Take the lowest height from the focal length and from how the camera is turned (upright or not), and point higher with wide lenses, while the points stay far enough apart for the fit.
- [ ] Alignment starts straight up, where there is the most sky and the least house, tree and haze, then goes on to points chosen for the lens and for the object that is wanted (owner, 2026-12-26). To solve: the mount stops at 80 degrees, and a photo straight up says little about the direction (azimuth), so lower points are still needed.
- [ ] The alignment pattern is shown before it starts and can be changed (owner, 2026-12-26). Default: straight up (as far as the mount goes), then four directions 90 degrees apart (N, E, S, W once north is known), tilted up by an angle taken from the lens. Settings: number of points, tilt, directions to leave out (house, trees). Slightly different tilts per direction, because equal ones pin the model down less well. Today: five points 72 degrees apart, 39 to 73 degrees up, not shown and fixed in the code (`pointing.choose_points`, `ALIGN_LOW`, `ALIGN_HIGH`).
- [ ] Notice that the camera does not look the way the tube does. First night with 0.12.1: judged from the pictures, the camera pointed lower the higher the mount went (about 12 degrees up at mount altitude 73). `sky_to_mount` has no solution within the limits for that. Compare the first solved photo with the mount's altitude and say it in plain words, before four more photos are taken.
- [ ] Remember the location (owner, 2026-12-26). The site is kept in the data folder, but the time has to be confirmed after every start: show the remembered site with one "Still here" button, and keep a list of named places.
- [ ] Remember how far the cable is turned and where the mount stood, also after a restart, and offer "Turn back": today the count starts at zero again, so somebody has to unwind the mount by hand first. After a power cut it cannot be known, and the page must say so.
- [ ] Setup asks for two things only (owner, 2026-12-26): the camera points up at the sky, and the mount stands level. Everything else the program does or finds out itself: connecting, calibrating with the camera on, time and site, and how the camera sits on the mount. For that, a camera that looks up while the tube is level has to work: then camera altitude = 180 - (mount altitude + 90), on the other side of the sky, and mount altitudes 0 to 78 cover 90 down to 12 degrees. Today `sky_to_mount` returns only the solution that is not flipped over, the plan takes the tube's height for the camera's, and the Sun check uses mount angles: all three have to change together, with a review, before this runs in daylight.
- [ ] A mount moved by hand: the counters do not see it, so the page goes on showing the old angle (happened 2026-12-26). Say so next to the angles, and offer "Set the zero again". An arrow that ends after 30 s (`JOG_MAX_S`) must say why it ended.
- [ ] Page for 0.14.0 (the program can do it, the page does not offer it yet). Status `defaults`: `camera_points` "forward"/"up", `lowest_deg` (null = what suits the lens), `setup`, `focal_mm`, `hardware`, `saved`, `ready`, `problem`. `POST /api/defaults` with any of `camera_points`, `lowest_deg`, `setup` saves for the connected mount and camera. In the guide: connect both devices at once; calibrate with the camera on when `reasons.calibrate` is empty, so not "Camera off the mount"; when `mount.camera_on` is true after it, no question about attaching.
- [ ] Camera pointing up by day: the Sun check in that frame, with a review. Also the live error while following (`driver.py`) weighs azimuth by the mount's height, not the camera's, so it reads too small for a camera low over the horizon.
- [ ] 0.13.0 and 0.14.0 (alignment pattern, camera up, camera on for the calibration, defaults) need an independent review and a night on the real mount.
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

After the first night with following (2026-12-26):

- [x] astro-id 1.1.4 (branch `stack-foreground`): 14 of 16 RAW photos were refused because of a lit tree.
- [x] Mount and camera in side bars that can be hidden; time and nearest town at the top; "Go there" says each step; a
      failed second check does not keep the mount from following; "Stop following" away from "Take photos".
- [x] Alignment settings kept per mount, camera and lens; a quick alignment with 3 photos.
- [x] The arrow keys work on the part that was clicked last (bright frame): pictures, or the mount.
- [x] One Setup area, one side bar for mount and camera, and a status that nothing can hide; expected error and a
      recommendation for every number of photos; alignment photos on one open side; how the mount stood last time.
- [x] A mount on a wedge (tilt = latitude) can be chosen; "level, no wedge" stays the normal setting. Not tried on the real mount.
- [ ] "Start over": stops everything, turns the mount back to its start, camera straight up.
- [ ] Turn the mount back before the program ends, or keep the cable turn over a restart.
- [ ] The stack: a photo after a gap of several minutes (cloud) is not lined up, because the search starts at the last
      one that fitted. A sparse field that turns about a still middle is taken for lamps.
- [x] The RAW stack has no blue and red star edges any more and an even sky (astro-id 1.2.0).
- [ ] Say before the photos how long an exposure keeps the corners sharp too (the picture turns), not only the middle.
- [ ] On the wedge the mount cannot reach the sky south of about 5 degrees declination south (its lower limit).

From the review of 2026-12-27 by two models (setup, page, photos); done: one answer sets everything up, nothing moves by
itself in daylight before an alignment, the solver starts at the target, the time left counts the photos still to be solved,
the camera's noise reduction is noticed, three photos are always far enough apart, STOP messages stay in view on a phone.

- [x] Second review: the Sun is no longer worked out while STOP waits; the saved camera setup is used whichever device
      connects first; an old saved "5 photos" becomes 4 once; following on a wedge ends at the horizon.
- [x] Three parts (control, photo, targets) with tabs; object list with type, brightness, height and direction, each with a filter.
- [ ] Say on the page when 3 photos need a lower lowest photo than the one that was set.
- [ ] A phone cannot open the page: the server listens on this computer only. Needs the owner's decision.
- [ ] Keep the level, the calibration and the alignment after a USB reconnection when the mount still says the same place.
- [ ] Keep the last calibration on file and only make a short check at the next connection.
- [ ] "Photos this way" as a direction in the sky, kept for each site.
- [ ] Compare the first alignment photo with where it should look, and stop when the camera looks elsewhere.
- [ ] Say on the page that the camera's saved setup was applied when it connected.
- [ ] The error after a GoTo is weighted by the mount's own altitude, which is wrong for a camera that points up.
- [ ] Stars in the middle are a little longer than explained: compare 4 and 15 seconds with the directions of both axes.
- [ ] Night colours by themselves after sunset; a help for focusing on a star.

A simple second camera for testing (Canon EOS Rebel T3i / 600D, owner's wish, 2026-12-28):

- [ ] Canon over USB behind the same `CameraPort`: connect, battery, M mode, shutter, ISO, f-stop, RAW + JPEG, one shot
      with both files, live view. Choose the camera by what is plugged in. Reference: libgphoto2.
- [ ] Sensor size and pixel size from the camera, not fixed to the A7R IV (`PIXEL_UM`, `lowest_for`).
- [ ] Focal length and f-stop typed in and kept for a lens that does not report them.
- [ ] Try the stack and the solver on real CR2 files of this camera.
