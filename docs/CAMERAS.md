# Cameras: support and minimum requirements

What a camera and lens must do to work with astro-rig, which ones do today, and what to check before buying one.
Last reviewed: 2026-12-28. "Tried" means on the real device; everything else is from documentation or general knowledge.

## In short
- **Works today:** Sony A7R IV over USB. Nothing else has been tried.
- **Next:** Canon DSLRs, starting with a cheap one for testing (see [TODO](TODO.md)).
- The page and the setup steps stay the same for every camera. Only a small translator (adapter) per brand is new.

## Minimum requirements

### Camera
| Function over USB | Needed? | Why |
|---|---|---|
| Take a photo and send the file to the computer | **must** | Alignment and "Go there" look at each photo at once |
| JPEG of every photo | **must** | The star solver and the page use it |
| Shutter time set from the computer, at least up to 15 s | **must** | Alignment takes 2 to 4 s, targets more |
| Manual mode (M) and manual focus | **must** | The exposure and focus must not change between photos |
| ISO set from the computer | should | Else it is set once by hand on the camera |
| RAW together with JPEG, both sent | should | Much better stacks |
| Live picture | should | Focusing and aiming; without it, take single photos |
| F-stop set from the computer | nice | Set by hand on fully manual lenses anyway |
| Battery level, power over USB or a mains adapter | nice | A cold night empties a battery in a few hours |
| Photos longer than 30 s (bulb) | not needed | The mount's limits come first, see [EXPOSURE](EXPOSURE.md) |

### Lens
| | Minimum | Better |
|---|---|---|
| Field for alignment | 0.5 degrees, solves in under 10 s | 40 degrees or more: one photo shows plenty of stars |
| Focal length | known: from the photo, or typed in | from the photo |
| Focus | can be fixed at infinity | a ring that turns smoothly and stays |
| Brightness | f/4 | f/2.8 or faster |

A fully manual lens (for example a 14 mm T3.1) tells the camera nothing. Its focal length and f-stop have to be typed in.
**This is not built yet.**

### Computer and cables
- Windows for the present USB code. The rest of the program is not tied to Windows.
- ASTAP with a star database: W08 for lenses up to about 85 mm, a deeper one for longer lenses.
- One data cable per device. A charging-only cable does not work.
- One program at a time may use the camera.

## Support by brand
Every camera speaks PTP, the common USB language. For control from the computer each brand adds its own commands. So there
is no single API for all, but one interface inside astro-rig (`CameraPort` in `astro_rig/session/ports.py`):

```
page and setup --> CameraPort --> Sony adapter   (tried)
                              --> Canon adapter  (planned)
                              --> Nikon adapter  (only if needed)
                              --> simulator      (always there)
```

| | Sony A7R IV | Canon EOS DSLR | Nikon DSLR |
|---|---|---|---|
| State | tried | planned | not planned |
| Exposure, ISO, take a photo | yes | yes | depends on the model |
| Live picture | yes | yes | many models |
| RAW + JPEG | yes, RAW comes first | expected | expected |
| Settings can be changed | with the dial on M | with the dial on M | depends on the model |
| Differences between models | some | fewest | most; the D3000 series is said to be limited |
| Plug | USB-C | T3i: Mini-USB | varies |
| Maker's own kit | needs an application form | EDSDK, needs registration | needs registration |

**Why own code and not one ready library:** libgphoto2 knows all three brands but is awkward on Windows. The makers' kits
may not be passed on with an open source program. Our Sony code talks through the driver Windows already has. The same way
is planned for Canon, with libgphoto2 as the reference and EDSDK as the fallback.

### Known quirks
**Sony A7R IV (tried)**
- PC Remote on, method USB. The dial on M.
- Two files per photo with RAW + JPEG. Both must be fetched, or the camera gets stuck.
- Long Exposure NR starts at 1 s and doubles the time of every photo. Turn it off in the menu.
- For a moment after connecting it reports settings that are not its own.

**Canon EOS (not tried)**
- EOS Utility can start with Windows and block other programs. Close it.
- Live view and taking a photo can get in each other's way; the adapter has to pause one for the other.
- Older bodies have no power over USB: spare batteries or a mains adapter.

## Candidates for a simple test camera
Prices are rough used prices for the body, end of 2026.

| Camera | Good for | Price |
|---|---|---|
| Canon T3i (600D) | testing; a fall does not hurt much | $100 to 150 |
| Canon T5i (700D) | the same, a little newer | $150 to 200 |
| Canon SL2 (200D), T7i (800D) | cleaner dark areas | $300 to 400 |
| Canon 80D | the same, sturdier, longer battery life | $350 to 450 |
| Canon 6D | full-frame, best of these for the night sky | $300 to 450 |

- The T3i with a 14 mm lens sees 77 x 56 degrees, close to the A7R IV with 20 mm (84 x 62). So the setup behaves the same.
- Be careful with the Canon M series and the T100: check first that a computer can control them.

### Check before buying
1. Battery and charger are there.
2. The USB port works: Windows finds the camera.
3. A photo with each lens; the picture is equally sharp on the left and on the right.
4. A 10 s photo at ISO 1600 with the cap on: few bright dots.
5. No scratches or fungus in the lenses, and the rings turn smoothly.

## Before a new camera counts as supported
Record the result, the date and the camera's firmware in [DETAILS](DETAILS.md).

- [ ] Connects ten times in a row, also after the cable was pulled.
- [ ] Every shutter time, ISO and f-stop that was set reads back the same.
- [ ] 50 photos with RAW + JPEG: 100 files, none stuck in the camera.
- [ ] Live picture before, during and after a series.
- [ ] The camera is switched off during a photo: the page says so and the mount can still be stopped.
- [ ] The solver recognises its photos; the sensor size and focal length are right.
- [ ] The stacker takes its RAW files.
- [ ] A whole setup on the real mount.

**In the program first:** the sensor and pixel size are fixed to the A7R IV today (`PIXEL_UM` in `session.py`,
`lowest_for` in `runs.py`). They must come from the camera.

## Safety on the mount
A short strap from the camera to the mount, loose enough to turn. Check the weight of camera and lens against the mount's
limit, and that the lens cannot hit the tripod.

## Sources
- gphoto, cameras a computer can control: https://gphoto.github.io/doc/remote/ (has the 600D and 6D; the list is incomplete)
- Canon's kit and its cameras: https://www.canon.co.nz/apps/eos-digital-software-development-kit
- EOS Utility blocking another program: https://bitbucket.org/Isbeorn/nina/issues/1209/can-not-select-canon-cameras-just-nikon
- What the A7R IV does over USB: measured, see [DETAILS](DETAILS.md)
