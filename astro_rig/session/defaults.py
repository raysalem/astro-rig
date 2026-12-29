"""What the user set once for this mount and camera, kept in the data folder and used again at the next start."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

from .runs import LOW_MAX, LOW_MIN
from .worker import SessionError

FORWARD, UP = "forward", "up"      # where the camera looks while the tube is level
LEVEL, WEDGE = "level", "wedge"    # how the mount stands on its tripod
PHOTOS = (3, 4, 5, 7, 9)              # pointing.plan.COUNTS
FACTORY = {"camera_points": FORWARD, "stands": LEVEL, "lowest_deg": None, "photos": 4, "setup": "", "focal_mm": None,
           "stood": None,                         # how the last alignment found the mount standing: lean_deg, lean_az, camera_deg
           "lowest_by_lens": {}}                  # focal length -> lowest_deg, for the lenses not in use now


def _checked(values: dict) -> dict:
    """Only what this program knows, each value of the right kind. Raises SessionError."""
    v = {**FACTORY, **{k: x for k, x in values.items() if k in FACTORY}}
    low, focal, lenses = v["lowest_deg"], v["focal_mm"], v["lowest_by_lens"]
    if v["camera_points"] not in (FORWARD, UP):
        raise SessionError("The camera points forward or up while the tube is level.")
    if v["stands"] not in (LEVEL, WEDGE):
        raise SessionError("The mount stands level or on its wedge.")
    if type(v["photos"]) is not int or v["photos"] not in PHOTOS:
        raise SessionError("Alignment takes 3, 4, 5, 7 or 9 photos.")
    stood = v["stood"]
    if stood is not None and not (isinstance(stood, dict) and set(stood) == {"lean_deg", "lean_az", "camera_deg"}
                                  and all(map(_number, stood.values()))):
        raise SessionError("The saved defaults are not readable.")
    if not isinstance(lenses, dict):
        raise SessionError("The saved defaults are not readable.")
    if any(x is not None and not (_number(x) and LOW_MIN <= x <= LOW_MAX) for x in (low, *lenses.values())):
        raise SessionError(f"The lowest photo can be {LOW_MIN:g} to {LOW_MAX:g} degrees up.")
    if focal is not None and not (_number(focal) and focal > 0) or not isinstance(v["setup"], str):
        raise SessionError("The saved defaults are not readable.")
    return v


def _number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


class Defaults:
    """`file` None: nothing is kept. Until both devices are connected the ones used last count."""

    def __init__(self, file: Path | None = None):
        self._file, self._all, self._last, self.problem = file, {}, "", ""
        self.mount = self.camera = ""
        self.toward: float | None = None         # mount azimuth of the open sky; not kept: its zero is new at every start
        self.south: float | None = None          # on a wedge: mount azimuth on the meridian; not kept either
        if file is not None and file.exists():
            try:
                saved = json.loads(file.read_text(encoding="utf-8"))
                old = saved.get("version", 1) < 2          # there 5 photos were the factory value, saved with everything else
                self._all = {str(k): _checked({**v, "photos": 4} if old and v.get("photos") == 5 else v) for k, v in saved["hardware"].items()}
                self._last = str(saved["last"])
            except (OSError, ValueError, KeyError, TypeError, AttributeError, SessionError):
                self._all, self._last = {}, ""
                self.problem = "The saved defaults could not be read. Set them again."

    @property
    def key(self) -> str:
        return f"{self.mount} + {self.camera}" if self.mount and self.camera else self._last

    @property
    def values(self) -> dict:
        return self._all.get(self.key, FACTORY)

    @property
    def camera_up(self) -> bool:
        return self.values["camera_points"] == UP

    @property
    def wedge(self) -> bool:
        return self.values["stands"] == WEDGE

    @property
    def photos(self) -> int:
        return self.values["photos"]

    def found(self, mount: str = "", camera: str = "") -> None:
        self.mount, self.camera = mount or self.mount, camera or self.camera

    def save(self, changes: dict) -> None:
        if not (self.mount and self.camera):
            raise SessionError("Connect the mount and the camera first: the defaults are kept for these two.")
        self._write(_checked({**self.values, **changes}))

    def remember_focal(self, focal_mm: float | None) -> None:
        """So that the next start knows the lens before the first photo. Each lens keeps its own lowest photo. Never worth
        an error."""
        if self.mount and self.camera and focal_mm and focal_mm != self.values["focal_mm"]:
            try:
                v = self.values
                if v["focal_mm"]:
                    lenses = {**v["lowest_by_lens"], f"{v['focal_mm']:g}": v["lowest_deg"]}
                    v = {**v, "lowest_deg": lenses.pop(f"{focal_mm:g}", None), "lowest_by_lens": lenses}
                self._write(_checked({**v, "focal_mm": focal_mm}))
            except SessionError as exc:
                self.problem = str(exc)

    def remember_stood(self, stood: dict | None) -> None:
        """What to do better at the next set-up. Never worth an error."""
        if self.mount and self.camera and stood:
            try:
                self._write(_checked({**self.values, "stood": stood}))
            except SessionError as exc:
                self.problem = str(exc)

    def _write(self, values: dict) -> None:
        key = self.key
        everything = {**self._all, key: values}
        if self._file is not None:
            try:
                self._file.parent.mkdir(parents=True, exist_ok=True)
                fresh = self._file.with_suffix(".new")
                fresh.write_text(json.dumps({"version": 2, "last": key, "hardware": everything}, indent=1), encoding="utf-8")
                os.replace(fresh, self._file)
            except OSError as exc:
                raise SessionError(f"The defaults could not be saved: {exc.strerror}.") from None
        self._all, self._last, self.problem = everything, key, ""

    def view(self) -> dict:
        return {**self.values, "hardware": self.key, "saved": self.key in self._all, "problem": self.problem, "toward": self.toward, "south": self.south,
                "ready": bool(self.mount and self.camera)}
