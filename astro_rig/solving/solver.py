"""Solver: JPEG bytes in, sky position or a plain-words reason out. Fits session.ports.SolverPort."""
from __future__ import annotations

import dataclasses
import logging
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from ._astro_id import HIPPARCOS, ExifInfo, engine, missing, read_exif

log = logging.getLogger("astro_rig.solving")

DEFAULT_LIMIT_S = 30.0
FULL_FRAME_MM = 36.0
BRIGHT_SKY = 60.0                  # median grey level (0-255) from which few stars point to cloud or twilight
_patching = threading.Lock()       # the engine is adjusted per solve (below), so one solve runs at a time


@dataclasses.dataclass(frozen=True)
class Solved:
    """``rotation_deg``: which way "up" in the photo points on the sky, from north through east, 0..360."""
    ok: bool
    reason: str = ""
    code: str = ""                 # cloud, too_few_stars, too_small, no_astap, no_star_list, no_catalogue,
    #                                no_focal, no_match, timeout, cancelled, bad_photo; "" when ok
    ra_deg: float | None = None    # J2000, frame centre
    dec_deg: float | None = None
    rotation_deg: float | None = None
    width_deg: float | None = None
    height_deg: float | None = None
    grade: str | None = None       # A, B or C (astro-id's grade of the fit)
    stars: int = 0                 # matched stars when ok, else stars found
    residual_px: float | None = None
    elapsed_s: float = 0.0
    log: tuple[str, ...] = ()      # what was tried, for debugging
    solution: engine.Solution | None = dataclasses.field(default=None, repr=False)   # for annotate


class _Stop(Exception):
    def __init__(self, code: str):
        self.code = code


class Solver:
    def __init__(self, limit_s: float = DEFAULT_LIMIT_S, mode: str = "coarse_fine",
                 sensor_width_mm: float = FULL_FRAME_MM):
        """``mode``: astro-id's "coarse_fine" (falls back to "full" by itself), "full" or "fast". ``sensor_width_mm`` is used when the photo does not
        state its 35 mm equivalent focal length."""
        if mode not in engine.SOLVE_MODES:
            raise ValueError(f"mode must be one of {engine.SOLVE_MODES}")
        self.limit_s, self.mode, self.sensor_width_mm = limit_s, mode, sensor_width_mm

    def solve(self, jpeg: bytes, shot=None, *, hint: tuple[float, float] | None = None,
              cancel: threading.Event | None = None, limit_s: float | None = None) -> Solved:
        """``shot`` gives ``focal_mm`` (else the photo's own data is used). ``hint``: expected (RA, Dec) in degrees;
        the search starts there and still reaches the whole sky. ``cancel`` may be set from any thread."""
        t0 = time.monotonic()
        limit = self.limit_s if limit_s is None else limit_s
        cancel = cancel or threading.Event()

        def done(code: str, reason: str, **kw) -> Solved:
            return Solved(False, reason, code, elapsed_s=time.monotonic() - t0, **kw)

        def check() -> float:
            """Seconds left; raises when there are none or the solve was cancelled."""
            if cancel.is_set():
                raise _Stop("cancelled")
            left = t0 + limit - time.monotonic()
            if left <= 0:
                raise _Stop("timeout")
            return left

        exe, db = engine.find_astap()
        if exe is None:
            return done("no_astap", "The solver ASTAP is not installed on this computer.")
        lists = engine.available_databases(db)
        if not lists:
            return done("no_star_list", f"ASTAP has no star list. Put one (W08 for wide lenses) in {exe.parent}.")
        if missing([HIPPARCOS]):
            return done("no_catalogue", "The star catalogue (Hipparcos, hip_main.dat) is not on this computer yet.")

        stopped = {"timeout": f"No position found within {limit:.0f} s.", "cancelled": "Solving was cancelled."}
        try:
            with tempfile.TemporaryDirectory(prefix="astro-rig-") as td:
                photo = Path(td) / "photo.jpg"
                photo.write_bytes(jpeg)
                try:
                    exif = self._exif(photo, getattr(shot, "focal_mm", None))
                except Exception as exc:
                    log.info("photo not readable: %s", exc)
                    return done("bad_photo", "The photo could not be read.")
                while not _patching.acquire(timeout=0.05):
                    check()
                try:
                    with _adjusted(check, hint):
                        check()
                        sol = engine.solve_image(photo, exif, use_fallback=False, mode=self.mode, epoch=_year())
                finally:
                    _patching.release()
        except _Stop as stop:
            return done(stop.code, stopped[stop.code])
        except OSError as exc:         # a cut-off JPEG opens but does not decode; ASTAP may fail to start
            log.warning("solve failed: %s", exc)
            return done("bad_photo", f"The photo could not be solved: {exc}")

        if not sol.solved:
            code, reason = _why(sol, exif, lists)
            return done(code, reason, stars=0 if sol.det is None else len(sol.det), log=tuple(sol.attempts))
        ra, dec = sol.center
        width, height = sol.fov_deg()
        return Solved(True, ra_deg=ra, dec_deg=dec, rotation_deg=_rotation(sol), width_deg=width, height_deg=height,
                      grade=sol.grade, stars=sol.matched, residual_px=sol.rms_px, elapsed_s=time.monotonic() - t0,
                      log=tuple(sol.attempts), solution=sol)

    def _exif(self, photo: Path, focal_mm: float | None) -> ExifInfo:
        exif = read_exif(photo)
        focal = focal_mm or exif.focal_mm
        if focal and exif.focal_mm and exif.focal35_mm:
            equivalent = focal * exif.focal35_mm / exif.focal_mm
        elif focal:
            equivalent = focal * FULL_FRAME_MM / self.sensor_width_mm
        else:
            equivalent = exif.focal35_mm or None
        return dataclasses.replace(exif, focal_mm=focal or None, focal35_mm=equivalent)


def _year() -> float:
    today = date.today()
    return today.year + today.timetuple().tm_yday / 365.25


def _rotation(sol) -> float:
    x, y = (sol.width - 1) / 2, (sol.height - 1) / 2
    centre, up = sol.wcs.pixel_to_world([x, x], [y, y - sol.height / 100])
    return float(centre.position_angle(up).deg) % 360.0


def _why(sol, exif, lists: set[str]) -> tuple[str, str]:
    """(code, plain words) for a photo that did not solve. What was seen is stated; the cause is only suggested."""
    n = 0 if sol.det is None else len(sol.det)
    edge = max(exif.width, exif.height)
    if n < engine.FEW_STARS and sol.det is not None and sol.det.background >= BRIGHT_SKY:
        return "cloud", f"The sky is bright and only {n} stars show: probably cloud, or it is not dark yet."
    if n < engine.FEW_STARS and edge < engine.TOO_SMALL_EDGE:
        return "too_small", (f"The photo is too small ({edge} px, {n} stars). Use one at least "
                             f"{engine.TOO_SMALL_EDGE} px wide.")
    if n < engine.LADDER_MIN_STARS:
        return "too_few_stars", f"Too few stars ({n}). Check for cloud, focus and the lens cap, or expose longer."
    if exif.focal35_mm is None:
        return "no_focal", "The focal length of the lens is unknown and no position was found without it."
    height = engine.span_deg(exif.height, engine.pixel_scale_deg(exif, exif.width, exif.height))
    if engine.pick_database(height, lists) is None:
        need = "W08" if height >= engine.WIDE_DB_FOV else "D50"
        return "no_star_list", f"ASTAP's {need} star list is needed for this lens ({height:.0f} degrees high)."
    return "no_match", (f"{n} points of light, but they match no part of the sky: cloud, trees, blur or a wrong "
                        "focal length.")


@contextmanager
def _adjusted(check, hint):
    """astro-id's solve_image takes no time limit, cancel or expected position. For one solve, its ASTAP call is
    replaced by one that does, and its slow steps ask ``check`` first."""
    def first_check(fn):
        def run(*args, **kw):
            check()
            return fn(*args, **kw)
        return run

    def run_astap(fits_path, fov, exe, db, timeout=None, downsample=None, tolerance=None):
        return _run_astap(check, hint, fits_path, fov, exe, db, downsample, tolerance)

    slow = ("detect", "detect_bg", "refit")
    old = {name: getattr(engine, name) for name in ("run_astap", *slow)}
    try:
        for name in slow:
            setattr(engine, name, first_check(old[name]))
        engine.run_astap = run_astap
        yield
    finally:
        for name, fn in old.items():
            setattr(engine, name, fn)


def _run_astap(check, hint, fits_path: Path, fov: float, exe: Path, db: Path | None, downsample, tolerance):
    """As astro_id.solve.run_astap, plus the starting position and a stop at any moment."""
    cmd = [str(exe), "-f", str(fits_path), "-fov", f"{fov:.3f}", "-r", "180"]
    if hint is not None:
        cmd += ["-ra", f"{hint[0] % 360 / 15:.5f}", "-spd", f"{hint[1] + 90:.4f}"]   # hours, degrees from the south pole
    if tolerance is not None:
        cmd += ["-t", f"{tolerance:g}"]
    if db:
        cmd += ["-d", str(db)]
        pick = engine.pick_database(fov, engine.available_databases(db))
        if pick:
            cmd += ["-D", pick]
    if downsample is not None:
        cmd += ["-z", str(downsample)]
    check()
    run = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        while True:
            try:
                run.wait(min(0.1, check()))
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if run.poll() is None:
            run.kill()
            run.wait()
    ini = fits_path.with_suffix(".ini")
    if not ini.exists():
        return None
    head = dict(line.split("=", 1) for line in ini.read_text(errors="replace").splitlines() if "=" in line)
    head = {k.strip(): v.strip() for k, v in head.items()}
    return head if head.get("PLTSOLVD", "F").upper() == "T" else None
