# astro-rig

Drive a GoTo telescope mount and a camera from one program: plate-solve alignment, a fast sky check, GoTo and a live stack.

Status: planning and Phase 0 hardware spikes. Nothing here drives hardware yet.

## Quick start

```sh
uv sync
uv run astro-rig --version
```

## What it does (planned)
- Site and time from phone GPS, the PC, a saved site, or typed in.
- One pass of about 5 wide-field shots that both aligns the mount and maps clear versus blocked sky, in under 5 minutes.
- Object GoTo limited to clear sky; imaging sequences with a live stack you can watch from a phone.
- First target: Celestron NexStar SE with the SkyPortal WiFi module and a Sony A7R IV; then any mount and camera meeting the minimum in [docs/DETAILS.md](docs/DETAILS.md).

## Learn more
[How it works](docs/DETAILS.md) · [Plans](docs/plans/) · [TODO](docs/TODO.md) · [Issues](docs/ISSUES.md)

## License
Not chosen yet.

## License
MIT, see [LICENSE](LICENSE). Credits: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
