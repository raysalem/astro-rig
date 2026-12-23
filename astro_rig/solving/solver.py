"""Solver: JPEG bytes in, sky position or a plain-words reason out. Fits session.ports.SolverPort."""
from __future__ import annotations

import dataclasses
import logging
import math
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from PIL import Image

from . import _winjob
from ._astro_id import HIPPARCOS, ExifInfo, data, engine, missing, pixels, read_exif

log = logging.getLogger("astro_rig.solving")

DEFAULT_LIMIT_S = 30.0
FULL_FRAME_MM = 36.0
BRIGHT_SKY = 60.0                  # median grey level (0-255) from which few stars point to cloud or twilight
SOUND_GRADES = ("A", "B")          # 100+ stars within 1 px, or 30+ within 2 px. C is not proof: on real photos a wrong
#                                    start still ends in a C fit with hundreds of stars 8 to 24 px off
CATALOGUE_MIN = 5000               # Hipparcos has 118 000 stars; a file with fewer than this is damaged
ASTAP_KEYS = ("CRPIX1", "CRPIX2", "CRVAL1", "CRVAL2", "CD1_1", "CD1_2", "CD2_1", "CD2_2")
_patching = threading.Lock()       # the engine is adjusted per solve (below), so one solve runs at a time


@dataclasses.dataclass(frozen=True)
class Solved:
    """``rotation_deg``: which way "up" in the photo points on the sky, from north through east, 0..360."""
    ok: bool
    reason: str = ""
    code: str = ""                 # cloud, too_few_stars, too_small, no_astap, astap_failed, no_star_list,
    #                                no_catalogue, bad_catalogue, no_focal, no_match, weak, timeout, cancelled,
    #                                bad_photo, error; "" when ok
    ra_deg: float | None = None    # J2000, frame centre
    dec_deg: float | None = None
    rotation_deg: float | None = None
    width_deg: float | None = None
    height_deg: float | None = None
    grade: str | None = None       # astro-id's grade of the fit: A or B when ok; C with code "weak"
    stars: int = 0                 # matched stars when ok, else stars found
    residual_px: float | None = None
    elapsed_s: float = 0.0
    log: tuple[str, ...] = ()      # what was tried, for debugging
    solution: engine.Solution | None = dataclasses.field(default=None, repr=False)   # for annotate


class _Stop(Exception):
    def __init__(self, code: str, reason: str = ""):
        self.code, self.reason = code, reason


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
        the search starts there and still reaches the whole sky. ``cancel`` may be set from any thread. Never raises:
        whatever goes wrong comes back as a reason."""
        t0 = time.monotonic()
        limit = self.limit_s if limit_s is None else limit_s
        cancel = cancel or threading.Event()

        def check() -> float:
            """Seconds left; raises when there are none or the solve was cancelled."""
            if cancel.is_set():
                raise _Stop("cancelled", "Solving was cancelled.")
            left = t0 + limit - time.monotonic()
            if left <= 0:
                raise _Stop("timeout", f"No position found within {limit:.0f} s.")
            return left

        try:
            solved = self._solve(jpeg, getattr(shot, "focal_mm", None), hint, check)
        except _Stop as stop:
            solved = Solved(False, stop.reason, stop.code)
        except Exception as exc:
            log.exception("solve failed")
            solved = Solved(False, "Solving failed because of an unexpected error; the log has the details.", "error",
                            log=(f"{type(exc).__name__}: {exc}",))
        return dataclasses.replace(solved, elapsed_s=time.monotonic() - t0)

    def _solve(self, jpeg: bytes, focal_mm: float | None, hint, check) -> Solved:
        exe, db = engine.find_astap()
        if exe is None:
            raise _Stop("no_astap", "The solver ASTAP is not installed on this computer.")
        lists = engine.available_databases(db)
        if not lists:
            raise _Stop("no_star_list", f"ASTAP has no star list. Put one (W08 for wide lenses) in {exe.parent}.")
        if missing([HIPPARCOS]):
            raise _Stop("no_catalogue", "The star catalogue (Hipparcos, hip_main.dat) is not on this computer yet.")
        trouble: list[str] = []            # ASTAP runs that broke off or answered nonsense
        with tempfile.TemporaryDirectory(prefix="astro-rig-", ignore_cleanup_errors=True) as td:
            photo = Path(td) / "photo.jpg"
            photo.write_bytes(jpeg)
            try:
                exif = self._exif(photo, focal_mm)
                with Image.open(photo) as im:      # all of it: a cut-off photo opens but does not decode
                    im.draft("L", (im.width // 8, im.height // 8))
                    im.load()
            except Exception as exc:
                log.info("photo not readable: %s", exc)
                raise _Stop("bad_photo", "The photo could not be read.") from exc
            while not _patching.acquire(timeout=0.05):
                check()
            try:
                _load_catalogue()
                with _adjusted(check, hint, trouble):
                    check()
                    reduce = engine.reduce_for(exif.width, exif.height)
                    with pixels.open_image(photo) as im:
                        gray = pixels.gray_pixels(im, reduce)
                    sol = engine.solve_gray(gray, exif, reduce, epoch=_year(), mode=self.mode)
            finally:
                _patching.release()

        tried = tuple(sol.attempts + trouble)
        if not sol.solved:
            if trouble:
                code, reason = "astap_failed", f"The solver ASTAP does not work properly: {trouble[-1]}."
            else:
                code, reason = _why(sol, exif, lists)
            return Solved(False, reason, code, stars=0 if sol.det is None else len(sol.det), log=tried)
        if sol.grade not in SOUND_GRADES:
            return Solved(False, "A position was found, but the stars do not fit it well enough to trust it: thin cloud, "
                          "blur, or too few stars.", "weak", grade=sol.grade, stars=sol.matched, residual_px=sol.rms_px,
                          log=tried)
        ra, dec = sol.center
        width, height = sol.fov_deg()
        return Solved(True, ra_deg=ra, dec_deg=dec, rotation_deg=_rotation(sol), width_deg=width, height_deg=height,
                      grade=sol.grade, stars=sol.matched, residual_px=sol.rms_px, log=tried, solution=sol)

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


def _load_catalogue() -> None:
    try:
        stars = len(data.hipparcos().hip)
    except Exception as exc:
        log.warning("star catalogue not readable", exc_info=True)
        raise _Stop("bad_catalogue", _DAMAGED) from exc
    if stars < CATALOGUE_MIN:
        log.warning("star catalogue has only %d stars", stars)
        raise _Stop("bad_catalogue", _DAMAGED)


_DAMAGED = ("The star catalogue on this computer is damaged. Delete hipparcos.npz and hip_main.dat in the astro-id data "
            "folder and set it up again.")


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
def _adjusted(check, hint, trouble):
    """For one solve, astro-id's ASTAP call is replaced by ours, which ends with this program and tells a broken ASTAP
    from a photo without a solution, and its slow steps ask ``check`` first."""
    def first_check(fn):
        def run(*args, **kw):
            check()
            return fn(*args, **kw)
        return run

    def run_astap(fits_path, fov, exe, db, timeout=None, downsample=None, tolerance=None, limits=None):
        return _run_astap(check, hint, trouble, fits_path, fov, exe, db, downsample, tolerance)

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


def _run_astap(check, hint, trouble: list[str], fits_path: Path, fov: float, exe: Path, db: Path | None, downsample,
               tolerance):
    """As astro_id.core.solve.run_astap, plus an end with this program and a reason when ASTAP itself is broken.
    A run that breaks off or answers nonsense counts as "no solution" and is noted in ``trouble``."""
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
    try:
        run = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        log.warning("ASTAP did not start: %s", exc)
        raise _Stop("astap_failed", f"The solver ASTAP is installed but could not be started ({exe}).") from exc
    _winjob.end_with_us(run)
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
    if run.returncode < 0 or run.returncode >= 0xC0000000:     # a crash; "no solution" is a small number
        trouble.append(f"it broke off with code {run.returncode:#x}")
        return None
    ini = fits_path.with_suffix(".ini")
    if not ini.exists():
        return None
    head = dict(line.split("=", 1) for line in ini.read_text(errors="replace").splitlines() if "=" in line)
    head = {k.strip(): v.strip() for k, v in head.items()}
    if head.get("PLTSOLVD", "F").upper() != "T":
        return None
    try:
        v = {k: float(head[k]) for k in ASTAP_KEYS}
        sound = (all(map(math.isfinite, v.values())) and abs(v["CRVAL2"]) <= 90
                 and v["CD1_1"] * v["CD2_2"] != v["CD1_2"] * v["CD2_1"])
    except (KeyError, ValueError):
        sound = False
    if not sound:
        trouble.append("its answer is damaged")
        return None
    return head
