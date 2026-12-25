# astro-rig: details

What the code cannot tell you. Do not re-describe code here: an agent reads the code for that.

## Architecture
```
 browser (this computer)   ──HTTP──►  astro-rig server (Python, FastAPI, 127.0.0.1:8765)
   control screen                      ├─ site+time : typed in, saved in the data folder; PC clock confirmed by the user
                                       ├─ mount     : adapter (first: Celestron through the NexStar+ hand control, USB; TCP kept for the WiFi module)
                                       ├─ camera    : adapter (first: Sony PTP vendor ops over USB via the Windows MTP driver, no SDK)
                                       ├─ solver    : ASTAP (via astro-id, submodule)
                                       ├─ pointing  : own alt-az model fit from solved frames (astropy)
                                       ├─ sky check : survey shots -> clear/blocked mask (planned)
                                       ├─ catalog   : objects well placed now (the mask is planned)
                                       └─ stack     : live stacking of solved frames (planned)
```
Code parts and what each may import: `docs/plans/2026-12-21-gui.md`, held by `tests/test_layers.py`.

`astro-rig serve` listens on this computer only. Everything it saves (photos by date, camera setups, `site.json` with the observing location) is in the data folder: `astro-rig` in the home folder, `astro-rig-simulated` with `--sim`. Other web pages are refused (Host, Origin and token checks), but any program or account on this computer can read the site from `/api/status` and use the page.

## Workflow (one night, the target; see the README for what works now)
1. Site and time: phone GPS through the browser, PC location, a saved site, or typed in. Time from the PC clock; warn if not NTP-synced.
2. Home: tripod level, mount at its index position, optic level and pointing north.
3. Sky check + alignment, one pass: 4 shots 90 deg apart in azimuth at about 35 deg altitude, plus the zenith, with a wide lens (reference: 20 mm on full frame, about 84 x 62 deg). Shots are small (JPEG S or downsampled), 2-4 s. A solved frame = clear sky there and one alignment point; an unsolved frame is split into tiles and star counts mark blocked areas. Target under 5 min (about 3 min estimated: 4 slews of 90 deg at 3-4 deg/s, plus 5 x ~10 s shoot/transfer/solve). Option: 8 directions at 45 deg, about 5 min.
4. Pick an object (GUI is a TODO; Stellarium stopgap first). Only objects in clear sky are offered.
5. Sequence: exposure x count, alt-az tracking, live stack, live page.

## Minimum requirements (generic pass)
- Mount: GoTo; alt/az (or RA/Dec) readable and settable from a PC (Celestron AUX/WiFi, ASCOM Alpaca, INDI).
- Camera: remote shutter + image download (Sony SDK, gphoto2, ASCOM, INDI).
- Optic: field >= 0.5 deg to solve in < 10 s; >= 40 deg for the sky check.
- PC: Windows, Linux or macOS with ASTAP and a star database.

## Decisions
| Date | Decision | Why | Rejected |
|---|---|---|---|
| 2026-12-20 | Own thin web app with device adapters | No existing tool does the sky check; a browser UI also works from a phone | NINA plugin (Windows/EQ-centric, reported Sony-driver crashes and CPWI sync errors), KStars/Ekos (needs Linux/INDI box) |
| 2026-12-20 | Camera on USB, mount on WiFi | The PC can join one Wi-Fi network (the mount module's hotspot); 61 MP files are slow over Wi-Fi | Camera Wi-Fi Direct (second network); travel router (later, generic pass) |
| 2026-12-20 | Own pointing model from plate solves; mount only reports and moves alt/az | Makes any alt/az-capable mount work; the sky check's solved frames are the alignment points | Hand-control SkyAlign; CPWI's model (SyncToAltAz not implemented, per user reports) |
| 2026-12-20 | Talk Celestron AUX directly over TCP, INDI celestron_aux as the protocol reference | The WiFi module speaks AUX; the hand-control (NexStar) protocol handshake fails on it | NexStar serial protocol; CPWI as a required dependency (kept as fallback) |
| 2026-12-20 | Sky check doubles as alignment | Saves a separate alignment pass; meets the 5 min target | Separate SkyAlign then survey |
| 2026-12-20 | Sony camera over USB through the Windows MTP driver's vendor-command passthrough (WPD MTP_EXT), Sony PTP ops from libgphoto2 as reference; exposure set from the PC (dial on M) | Works on the A7R IV with no install, licence or form; the owner asked for the simplest route | Sony Camera Remote SDK (application form, C++ wrapper), python-gphoto2 (no Windows wheels; needs a WinUSB driver swap), WIA TakePicture (not implemented by the driver) |
| 2026-12-20 | Reuse ASTAP solving and stacking from astro-id rather than copying | Already built and tested | New solver wrapper |
| 2026-12-21 | Mount over USB through the hand control, not WiFi | Works on the owner's rig with one cable, in both of its USB modes | WiFi module (the driver can open a TCP address from code; `serve` has no option for it, not tested) |
| 2026-12-21 | A stop counts only when the mount acknowledged it and both axes stand still; hold-to-move with a 0.6 s watchdog; arrows frozen during a GoTo | A motor that keeps turning is the main risk; the owner asked for the freeze | Trusting that a stop was sent |
| 2026-12-21 | Every GoTo keeps 20 deg from the Sun over the whole path, plus margins while the mount is not aligned | Before alignment both angles are guesses | Checking only the end point |
| 2026-12-21 | Only solver grades A and B count | Grade C can be a wrong position, and it decides where the mount points | Accepting every solve |
| 2026-12-21 | astro-id as a pinned git submodule in `vendor/`, sparse, used only by `solving/` and `annotate/` | One copy of the solver; updates are a deliberate pin change | Copying its files (fixes would not travel); a shared repo now (later, once its core is separated) |

| 2026-12-22 | The photo stack is astro-id's `combine.PhotoStack`; here only a thread and the page | Other programs can use the same engine (owner) | An engine of our own; Siril (GPL, no JPEG in live mode) |
| 2026-12-22 | Stacking runs beside the photos and never delays them or STOP; a bad photo is left out with a reason, and a person can overrule it | A photo cannot be taken again, a stack can be made again | Stacking between two photos |
| 2026-12-22 | With real devices photos are solved and named, while alignment, GoTo and objects stay off | Naming moves nothing | Waiting for the GoTo check |
| 2026-12-23 | 0.9.1: the dust check is told the views: `dust.check` takes one item per place in the sky (its photo or photos); the first photo used of each is `DustCheck.add(new_view=True)`, more of that place `False` (astro-id 0.17.1). An alignment passes one item per solved point. Places near trees or a roof (`DustReport.unsure`) are kept apart from the spots and circled in blue with "?" on the dust picture, which is made for them alone too; the text from astro-id says why | Each point is a slew to a new star, so the program knows the views; guessing them from the photos merged directions when a roof or dark corners were in every photo | Letting astro-id tell the views (`new_view=None`); hiding the uncertain places (dust near a tree would go unseen); circling them like spots (they may be leaves) |
| 2026-12-23 | dev-notes 1.7.0 (`adopt.py migrate`): the AGENTS.md block, `.dev-notes.toml`, a PR template and a bug template. Bugs are GitHub Issues (docs/ISSUES.md stays as the list of them); the plans in docs/plans/ are finished and stay as the record; a new plan is a draft PR description | the owner moved every repo to 1.7.0 | keeping 1.4.1 (the check warns, D9) |
| 2026-12-23 | A shot always has a JPEG; the RAW comes with it (file type RAW + JPEG) and only the stack uses it. RAW only is refused before the shutter opens. Alignment and centring set JPEG for the run and put the file type back | The page, the solver, the names and the dust check work on a JPEG; the RAW costs seconds and 61 MB per photo | Making a JPEG from the RAW here; RAW in alignment photos |
| 2026-12-23 | A shot whose files are not as asked raises `IncompleteShot` with the files that came (`PartOfShot` in the session); the sequence saves them, says so and stops | The bytes exist nowhere else, and a `Shot` without a JPEG would break everything that reads one | Returning a half `Shot`; writing files in the camera adapter |
| 2026-12-23 | JPEG and RAW are saved under one stem that no file of the day has. If the RAW cannot be written the JPEG is saved and the sequence stops; half-written files are removed. A sequence is refused when the disk has less than 105 MB per photo with RAW, 45 MB without | Programs, astro-id too, take equal stems for one photo | Numbering each file for itself |
| 2026-12-23 | One stack is made from RAW or from JPEG, never both: the first photo decides. The engine gets the RAW's path, solving and naming always read the JPEG | Their pixel values are not comparable | Choosing per photo |
| 2026-12-23 | The simulator offers JPEG only; RAW + JPEG is tested with fakes | A real ARW cannot be written, and a made-up file would be left out of every simulated stack | A small stand-in file as RAW |
| 2026-12-23 | 0.10.0: after every connection the mount has to pass a calibration before the camera goes on it: following both ways on each axis and on both, a 5 degree GoTo and back, movement after a stop. Each error has a limit in `session/calibration.py`; outside it alignment, GoTo to objects and following stay off. Then the user confirms that the camera is attached. The alignment has a limit too (0.3 degrees rms) | The owner asked for it: errors measured and compared with bounds every time, and nothing on the mount while it proves itself. The first runs on the real mount gave 3 to 10 arcsec (following, settled) and up to 0.05 degrees (GoTo) | A check once per rig; a lock in the code |
| 2026-12-23 | Following (`Mount.track`) is a loop in the driver under the same stop, limits and watchdogs as a GoTo; it starts by itself after centring, goes on when the page is closed, and ends with STOP | A reload of the page must not cost the night; at the speed of the sky it does no harm | Tracking in the session; the hand control's own tracking (needs its own alignment) |

## Gotchas
- Import `astro_id.core` (and `astro_id.combine`), never the old module paths or `astro_id.catalogs`: those switch astro-id's downloads on again.
- Stacking a 61-megapixel photo takes 6 to 20 s on a laptop, longer on battery, so the stack runs behind the camera.
- The WiFi module likely accepts one TCP client: close the SkyPortal phone app before connecting.
- AUX alt-az tracking needs rate updates (the INDI driver needed PID tuning); older SE motor boards (MC below 6.12) answer some AUX commands badly. Read the motor-board version first.
- Alt-az frames rotate: keep subs short; the stacker derotates by solving each frame.
- Sony bodies need PC Remote set to USB, and on Windows the MTP driver.
- A7R IV: MENU → Network → PC Remote Function → PC Remote On and PC Remote Cnct Method USB (a body left on Wi-Fi shows up as a "Sony DSC" mass-storage drive, USB PID 0CCA). In remote mode Windows lists a WPD device "ILCE-7RM4" (PID 0CCC, driver "MTP USB Device") with no card storage. The Sony SDK needs an application form on Sony's site (US: a sales contact form); there is no direct download.
- A7R IV (firmware 1.20) over WPD: Sony protocol 0x012C, 90 extended properties. One shot (JPEG Extra fine, 9504x6336, 14.4 MB): trigger 0.30 s, ready 1.84 s after release, download 0.66 s (USB-C, short cable), 2026-12-20. ObjectInfo reports width/height 0; read them from the file. With AF on, the body fires only after focus locks: hold the shutter until 0xD213 = 2 (about 1 s indoors), else no image (GitHub #1); in manual focus (0x500A = 1) no wait is needed: trigger 0.28 s, ready 1.7 s, download 0.6 s (2026-12-21). Shots 2-4: focus 1.0 s, ready 1.2 s, download 0.6 s. WIA's TakePicture is "Not implemented" (0x80004001). If 0xD215 >= 0x8000 before a shot, an old image is still in camera RAM (libgphoto2: only a USB reconnect clears it).
- Camera settings (works, 2026-12-21): with the body reporting M (exposure mode 0x500E = 1) and the enabled flag = 1, 0x9205 sets ISO 0xD21E (0xFFFFFF = Auto), shutter 0xD20D (numerator<<16 | denominator; 2 s = 20/10), f-number 0x5007 (x100), white balance 0x5005 and focus mode 0x500A (1 = MF; 0x8005 = AF-A), each read back in 0.3-1.0 s. When the body is in Intelligent Auto (mode 0x00048000, enabled = 2) it answers 0x2001 (OK) and changes nothing, so only the read-back counts. On 2026-12-20 the body kept reporting Intelligent Auto with the screen showing M; after a battery change and a fresh start it reported M (which of the two fixed it is not known). Right after a shot the body locks all settings for a moment (enabled = 2), so a setter waits for the unlock. Image size 0xD203: 1 = L (9504x6336, 12-18 MB), 3 = S (4752x3168, 4.9 MB, download 0.2 s). Live view: GetObject on handle 0xFFFFC002 gives a 1024x680 JPEG after a header, 23 frames/s; polled too fast it answers 0x200F, which only means no new frame. Seen once after a power cycle: the body as HID 054C:0994 instead of the WPD device 054C:0CCC.
- A7R IV files (measured 2026-12-23): file type 0xD253 = 1 RAW, 2 RAW + JPEG, 3 JPEG; JPEG quality 0xD252 = 1 extra fine, 2 fine, 3 standard (15.3, 6.6, 3.7 MB for one dark photo; an overexposed extra fine one can be 40 MB). Both are uint8 and set with 0x9205 like the others. With RAW + JPEG one shot gives two files through the same handle 0xFFFFC001, RAW first: ARW (ObjectInfo format 0xB101, 61.4 MB, 2.4 s), then JPEG (0x3801, 0.75 s), with the same stem. 0xD215 stays >= 0x8000 until the second is fetched, then it is 0. Up to 0.9.1 `shoot()` fetched one file: it took the RAW for the JPEG and left the JPEG stuck in the camera, so the next shot was refused.
- A7R IV long exposure noise reduction is on in the body and starts at 1 s (2026-12-23): a photo is ready 2.45 s after the release at 0.8 s, 3.98 s at 1 s, 5.92 s at 2 s, 9.95 s at 4 s. 0xD215 goes 0, 1 (not ready), 0x8001. So `shoot()` waits 35 s + 2 x exposure.
- Not checked on the body: whether RAW only locks the JPEG size and quality. In case it does, `SonyCamera._apply` sets file type RAW last and any other file type before them.
- A `Shot` with RAW is about 75 MB: nothing may hold it after saving. `DeviceWorker._run` drops its last job for that, because its future holds the result.
- A7R IV just after the connection (2026-12-22): for a moment it reports values that are not its own (shutter 0xFFFFFFFF, focus "mf" while the body was on AF-A). A setter that trusted them skipped the write. So the adapter waits for a real shutter speed, and `apply` checks all settings again at the end.
- Site and clock in the alignment (computed from the four real points of 2026-12-22): a wrong site, hour or date changes neither the fit (0.10 degrees) nor where the mount points, because a constant error is one fixed turn of the sky and the fitted rotation takes it up. A clock that changes after the alignment does matter: 1 minute moves the aim by up to 0.25 degrees, 10 minutes by up to 2.5. So never set the clock between aligning and shooting. Site and time must still be right for what is above the horizon, the Sun check, the Moon and the planets.
- comtypes: the portabledeviceapi and portabledevicetypes type libraries define twin structs; use the API module's key/value types throughout or calls fail with "expected LP__tagpropertykey".
- The NexStar SE base has no USB port (AUX, camera and power only). USB goes through the NexStar+ hand control's mini-USB (Mini-B) port: Windows sees a Prolific PL2303GL serial port, and it passes AUX straight through at 115200 baud, no flow control, no echo of our packets. 19200 baud with RTS/CTS (INDI's setting for the base PC/AUX port) gets no answer there. Measured 2026-12-20, owner present. So "USB" in this repo means the hand control is always on the bus.
- The hand control's USB port has two modes, and which one is active can change between sessions (cause unknown): raw AUX at 115200 (2026-12-20) or the NexStar protocol at 9600 (2026-12-21, firmware 5.31, no answer at 115200). `--mode auto` sends an echo (`Kx`) at 9600 first. In NexStar mode motor commands go through `P` passthrough: `P, 1+n, device, command, 3 data bytes, reply length`; the reply is that many bytes then `#`. If the motor does not answer, one extra byte comes before the `#`, so a lone `#` check is not an acknowledgement.
- On that SE (both motor boards firmware 5.20), command acks carry one data byte `01` (INDI expects none), GET_VER answers 2 bytes (`05 14` = 5.20) instead of 4, positions read 0/0 at power-on before any alignment, and the hand control itself did not answer GET_VER at 0x04 or 0x0D.
- The dust check runs on its own thread, one at a time (`Alignment._one_dust`). A new alignment sets the old check's stop event; `dust.check` asks it before each photo, so the old one ends within one photo (a photo being read is not interrupted) and a new one waits for it (GitHub #2). `Session.close` sets the stop event of a check still running (0.9.1), so it ends within one photo instead of reading the rest after the program closed.
- USB alone powers the hand control: its screen is lit and it answers `K` and `V` while the mount itself is off or unplugged (2026-12-23). Only a reply from a motor board proves that the mount has power; `Mount` says so when it connects.
- Guide rates (0x06/0x07) are 3 bytes in units of 1/1024 arcsec/s; on the SE (firmware 5.20) through the hand control's `P` passthrough both axes turn the way the sign says and hold the path to about 10 arcsec at 60 arcsec/s (2026-12-23).
- A power cut shorter than a second restarts the motors' counters at 0 without a lost connection. `Mount._remember` finds it by the size of the change, also during a move, and only a new connection may move again.
- Windows ends a console program whose window is closed without telling Python. `web.server.stop_when_closed` stops the mount first (tried with a real window 2026-12-23). A crash or a pulled cable still leaves the motors running at their last speed.
- The fields of `driver._Motion` are filled by position: new ones go to the end. One put before `press` made every held arrow end after 0.6 s.
- Fixed rate 7 on AZM = 1.04 deg/s (4 s nudges, readback steady after stop, returned within 0.03 deg).

- The astro-id submodule has a relative URL (`../astro-id.git`), so it is found next to wherever astro-rig was cloned from; for a local clone set `git config submodule.vendor/astro-id.url <where astro-id is>` first. A full checkout works: `testpaths` in `pyproject.toml` keeps pytest out of astro-id's own tests. An empty `vendor/astro-id` (a new worktree or a clone without `--recurse-submodules`) makes every `uv` command fail with "astro-id references a workspace in `tool.uv.sources` but is not a workspace member": run `git submodule update --init` first. To save space, in `vendor/astro-id`: `git sparse-checkout set --no-cone /astro_id/ /pyproject.toml /README.md /LICENSE /THIRD_PARTY_NOTICES.md` (not stored in the repo). The first import after install is slow (tens of seconds on the laptop), later ones are not.

## Sources (checked 2026-12-20)
- INDI Celestron AUX driver: https://stellarmate.com/devices/mounts/celestron/248-celestron-aux.html
- SE motor-board issue: https://www.github.com/indilib/indi-3rdparty/issues/685
- NexStar handshake fails over WiFi: https://bugs.kde.org/show_bug.cgi?id=389390
- CPWI: https://celestron.com/CPWI · sync report: https://forums.sharpcap.co.uk/viewtopic.php?p=26085
- A7R IV PC Remote: https://helpguide.sony.net/ilc/1930/v1/en/contents/TP0002728092.html
- Sony Camera Remote SDK: https://support.d-imaging.sony.co.jp/app/sdk/en/index.html
- Sony PTP vendor ops (protocol reference, LGPL): https://github.com/gphoto/libgphoto2 `camlibs/ptp2` (ptp.h, ptp.c, library.c)
- ASCOM Sony driver (fallback): https://github.com/dougforpres/ASCOMSonyCameraDriver
