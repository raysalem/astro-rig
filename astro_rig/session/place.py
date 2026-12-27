"""Where and when: the site the user typed in and the clock everything uses.

The site is somebody's home, so it is written to the data folder only. It never goes into a log, an
error text or a photo.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .towns import near
from .worker import SessionError

Clock = Callable[[], datetime]


@dataclass(frozen=True)
class Site:
    lat_deg: float
    lon_deg: float               # east positive
    height_m: float = 0.0

    def __post_init__(self):
        # written so that "not a number" is refused too
        for ok, text in ((-90 <= self.lat_deg <= 90, "The latitude is -90 to 90 degrees."),
                         (-180 <= self.lon_deg <= 180, "The longitude is -180 to 180 degrees."),
                         (-500 <= self.height_m <= 9000, "The height is -500 to 9000 m.")):
            if not ok:
                raise SessionError(text)


class Place:
    """`file` None: a fixed, simulated site and clock that need no confirmation."""

    def __init__(self, file: Path | None = None, site: Site | None = None,
                 clock: Clock = lambda: datetime.now(timezone.utc)):
        self._file, self.site, self.clock = file, site, clock
        self.time_ok = file is None
        self.problem = ""
        if file is not None and file.exists():
            try:
                saved = json.loads(file.read_text(encoding="utf-8"))
                self.site = Site(*(float(saved[k]) for k in ("lat_deg", "lon_deg", "height_m")))
            except (OSError, ValueError, KeyError, TypeError, SessionError):
                self.problem = "The saved site could not be read. Enter it again."

    def change(self, site: Site) -> None:
        if self._file is None:
            raise SessionError("The simulated site is fixed.")
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            fresh = self._file.with_suffix(".new")
            fresh.write_text(json.dumps(asdict(site)), encoding="utf-8")
            os.replace(fresh, self._file)
        except OSError as exc:
            raise SessionError(f"The site could not be saved: {exc.strerror}.") from None
        self.site, self.problem = site, ""

    def missing(self) -> str:
        if self.site is None:
            return "Enter the site first."
        return "" if self.time_ok else "Confirm the time first."

    def view(self) -> dict:
        return {"site": asdict(self.site) if self.site else None, "fixed": self._file is None,
                "near": near(self.site.lat_deg, self.site.lon_deg) if self.site else "",
                "problem": self.problem, "time_ok": self.time_ok,
                "now": self.clock().astimezone(timezone.utc).isoformat(timespec="seconds")}
