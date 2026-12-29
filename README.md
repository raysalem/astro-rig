# astro-rig

Drive a GoTo telescope mount and a camera from one program: plate-solve alignment, a fast sky check, GoTo and a live stack.

Status: early. The control screen runs a whole alignment, object GoTo and photo sequence on a **simulated** mount and camera. With real devices, alignment, object GoTo and following the sky open after the mount has passed its calibration (see below). **Arrows, diagonals, a 5 degree GoTo and slow following have run on the real mount; the calibration on the page, a whole alignment and following a star have not: treat their first use as a test, at night.** Developed with a Celestron NexStar 5SE through its NexStar+ hand control (USB) and a Sony A7R IV (USB) on Windows 11; the camera part was checked on the real camera.

## Quick start
```sh
git clone --recurse-submodules <this repository>
cd astro-rig
uv sync --all-packages
uv run astro-rig serve --sim
```
Then open http://localhost:8765. `--sim` uses no hardware; leave it out for the real mount and camera.

Alignment also needs the free solver [ASTAP](https://www.hnsky.org/astap.htm) with a star database (W08 for lenses up to about 85 mm) and astro-id's star catalogues (`uv run astro-id setup`, once).

## Starting with a real mount
1. Set the tube level and put the camera on. Say once, under Setup, whether it then points straight up or forward; that is kept.
2. Give the mount its own power (USB alone lights the hand control, not the motors) and switch it on. Plug in the camera.
3. Press "Connect mount and camera". The first time, enter where you are.
4. After dark, read the question at the top of the page and press "Yes, set it up". The mount measures its errors (at most 5 degrees each way), then takes four photos of the stars and aligns: about 3 minutes in the simulator, by itself. Stay at its switch. Outside a limit, alignment, objects and following stay off.

After every reconnection or power cut all this starts again. Without a camera, or by day with the camera off, the mount can still be calibrated on its own. A mount on a wedge can be chosen under Setup ("level, no wedge" is normal); that was only tried in the simulator.

## Before you move a real mount
- Stay at the mount with a hand near its power switch. **If it keeps moving after you let go, switch it off.**
- Level the tube, then switch the mount on: angles and altitude limits count from there, and it cannot feel being turned by hand.
- Check that the cables are not wound around the mount each time before you connect: the 270 degree cable limit counts from each connection, not from switch-on.
- Start on slow with short presses. The right arrow turns the mount clockwise, seen from above.
- A move can end by itself, for example with "the mount did not answer". That is the safe stop: let go, wait a few seconds and press again. After such a fault the mount can turn on for up to about 5 seconds, so stay on slow.
- The arrows do not protect the camera from the Sun. Keep the lens capped by day.
- STOP, Ctrl+C and closing the program's window stop the mount. A crash, an empty battery, a closed lid or a pulled USB cable cannot: **the motors then go on, also while following. Switch the mount off.** So do not leave it alone for long.

## What it does
- **Guide:** a bar at the top of the page says which of the six steps you are at, what is happening, about how long it still takes, and has one button for the next step. Targets of the queue that were not done stay there until you have seen them.
- **Align:** photos in several directions, each solved from its stars, give a pointing model of the mount.
- **Object:** a list of what is well placed now; GoTo with a Sun check, then photo, solve and correct until the object is centred. Your own objects, such as tonight's comet, are added with their coordinates.
- **Queue:** a list of objects, each with its minutes and exposure; the mount goes from one to the next, follows it and takes photos of it for its time. Paste a whole list (`M45 60, Vega 3 min, M31 1.5 h`, or an AstroHopper watch list) or add them one by one. Change the order, skip or stop at any time. After the last target the mount stands still. Tried on the simulator only.
- **Following:** starts by itself once an object is in the middle, and goes on until STOP, also when the page is closed. The picture still turns slowly, so the page shows how long an exposure stays sharp in the corners.
- **Photos:** exposure and count, saved on this computer as JPEG, or as RAW + JPEG (set the file type under Camera; the simulator has JPEG only). With RAW + JPEG the combined picture is made from the RAW files. The page shows the longest exposure without star trails, with and without following. While photos come in, they are lined up and combined into one picture; blurred or clouded ones are left out, with the reason, and you can overrule that. Every photo can be opened on its own, with or without the names of what is in it. The combined picture is saved beside the photos (`.jpg` and `.fits`).
- **Always there:** STOP, live view, camera settings, saved setups, and the arrows, diagonals included: hold a button, or one or two arrow keys (frozen while Align or Object moves the mount).

Planned: a map of clear and blocked sky, use from a phone, more mounts and cameras.

## Learn more
[How it works](docs/DETAILS.md) · [Cameras](docs/CAMERAS.md) · [Exposure and mount accuracy](docs/EXPOSURE.md) · [Plans](docs/plans/) · [TODO](docs/TODO.md) · [Issues](docs/ISSUES.md)

## License
MIT, see [LICENSE](LICENSE). Credits: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
