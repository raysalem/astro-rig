# astro-rig

Drive a GoTo telescope mount and a camera from one program: plate-solve alignment, a fast sky check, GoTo and a live stack.

Status: early. The control screen runs a whole alignment, object GoTo and photo sequence on a **simulated** mount and camera. With real devices the camera, live view, photos and the hold-to-move arrows are enabled; alignment and object GoTo stay off until they have been checked on the real mount. **The single arrows have run on the real mount. Diagonal moves, GoTo and alignment have not: treat their first use as a test.** Developed with a Celestron NexStar 5SE through its NexStar+ hand control (USB) and a Sony A7R IV (USB) on Windows 11; the camera part was checked on the real camera.

## Quick start
```sh
git clone --recurse-submodules <this repository>
cd astro-rig
uv sync --all-packages
uv run astro-rig serve --sim
```
Then open http://localhost:8765. `--sim` uses no hardware; leave it out for the real mount and camera.

Alignment also needs the free solver [ASTAP](https://www.hnsky.org/astap.htm) with a star database (W08 for lenses up to about 85 mm) and astro-id's star catalogues (`uv run astro-id setup`, once).

## Before you move a real mount
- Stay at the mount with a hand near its power switch. **If it keeps moving after you let go, switch it off.**
- Level the tube, then switch the mount on: angles and altitude limits count from there, and it cannot feel being turned by hand.
- Check that the cables are not wound around the mount each time before you connect: the 270 degree cable limit counts from each connection, not from switch-on.
- Start on slow with short presses. The right arrow turns the mount clockwise, seen from above.
- A move can end by itself, for example with "the mount did not answer". That is the safe stop: let go, wait a few seconds and press again. After such a fault the mount can turn on for up to about 5 seconds, so stay on slow.
- The arrows do not protect the camera from the Sun. Keep the lens capped by day.
- While it moves, do not close the program or let the computer sleep: a stopped program cannot stop the mount.

## What it does
- **Align:** photos in several directions, each solved from its stars, give a pointing model of the mount.
- **Object:** a list of what is well placed now; GoTo with a Sun check, then photo, solve and correct until the object is centred.
- **Queue:** a list of objects, each with its minutes and exposure; the mount goes from one to the next and takes photos of each for its time. Change the order, skip or stop at any time. Simulated only so far, like Object.
- **Photos:** exposure and count, saved on this computer. The mount does not follow the sky yet, so the page shows the longest exposure without star trails. While photos come in, they are lined up and combined into one picture; blurred or clouded ones are left out, with the reason, and you can overrule that. Every photo can be opened on its own, with or without the names of what is in it. The combined picture is saved beside the photos (`.jpg` and `.fits`).
- **Always there:** STOP, live view, camera settings, saved setups, and the arrows, diagonals included: hold a button, or one or two arrow keys (frozen while Align or Object moves the mount).

Planned: following the sky, a map of clear and blocked sky, use from a phone, more mounts and cameras.

## Learn more
[How it works](docs/DETAILS.md) · [Plans](docs/plans/) · [TODO](docs/TODO.md) · [Issues](docs/ISSUES.md)

## License
MIT, see [LICENSE](LICENSE). Credits: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
