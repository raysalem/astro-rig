"""Solved photo -> named objects, labels and a labelled picture: a thin adapter over astro-id."""
from __future__ import annotations

import math
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from astro_rig.solving import NAMING, DataFile, MissingData, missing, require

from ._astro_id import Obj, Site, build_annotations, draw_overlay, identify, legend_text, measure_glow

MOON_MIN_DEG = 0.25                # what stands for the Moon must be at least half its width; a star is far smaller

__all__ = ["Annotated", "DataFile", "MissingData", "Site", "annotate", "draw", "missing_files"]


@dataclass(frozen=True)
class Annotated:
    payload: dict                  # astro-id annotation payload v1 (vendor/astro-id/ANNOTATIONS.md)
    objects: list[Obj] = field(repr=False)     # what the payload and draw() show
    clock_wrong: bool = False      # the solved field was below the horizon at this time and site
    best_fit_time: datetime | None = None   # when the Moon or a planet fits the photo, if that is not ``when``
    left_out: tuple[str, ...] = ()  # Sun, Moon, planets that only the unconfirmed clock puts in the photo

    def tags(self, min_confidence: int = 65) -> list[str]:
        """What a person would call the photo: constellations, planets, bright deep-sky objects, asterisms."""
        return sorted({o.tag for o in self.objects
                       if o.taggable and not o.held and o.confidence >= min_confidence})


def missing_files() -> list[DataFile]:
    """The catalogue files naming needs that are not on this computer. Empty: naming works offline."""
    return missing(NAMING)


def annotate(solution, when: datetime, site: Site | None = None, *, jpeg: bytes | None = None,
             clock_confirmed: bool = False, tolerance_min: float = 15.0, min_confidence: int = 65) -> Annotated:
    """Names what is in a solved photo (``Solved.solution``).

    ``when`` (with a time zone) only places the Sun, Moon and planets, and with ``site`` checks the horizon. With
    ``clock_confirmed`` False a body whose place rests on the clock is never tagged, and shown only if the photo has
    something fitting at that place (else it is in ``left_out``). ``jpeg``, the same photo, lets glowing objects (M42, M31) count as seen; without it they are only predicted."""
    if when.tzinfo is None:
        raise ValueError("when needs a time zone")
    if solution is None or not solution.solved:
        raise ValueError("the photo is not solved")
    require(NAMING)
    if jpeg is not None:
        with _on_disk(jpeg) as photo:
            solution.glow = measure_glow(photo, solution.width, solution.psf_px)
    found = identify(solution, when, tolerance_min, site, "config" if clock_confirmed else "exif",
                     min_confidence=min_confidence)
    legend = legend_text(when, tolerance_min, solution.solver, solution.grade, solution.matched)
    best = found.best_fit_time if found.time_flag else None
    if best is None and found.planet_fit is not None and found.planet_fit.outside:
        best = found.planet_fit.best_fit_time
    clock_wrong = bool(found.sky and found.sky["below_horizon"])
    shown, left_out = [], []
    for o in found.objects:
        hide = o.held and (clock_wrong or not _seen(o, found, solution))
        (left_out if hide else shown).append(o)
    return Annotated(build_annotations(shown, solution, solution.width, solution.height, legend), shown, clock_wrong,
                     best, tuple(o.name for o in left_out))


def _seen(body: Obj, found, solution) -> bool:
    """Does the photo show something at a held body's place? astro-id's own verdict, but for the Moon it takes any
    bright source up to 1.5 degrees away, so here that source must also be large and not a named star."""
    check = found.checks.get(body.name) or {}
    if not check.get("seen"):
        return False
    if body.kind != "moon":
        return True
    det = solution.det
    x, y = check["src_x"], check["src_y"]
    radius = math.sqrt(float(det.npix[((det.x - x) ** 2 + (det.y - y) ** 2).argmin()]) / math.pi)
    if any(o.kind == "star" and o.held is None and math.hypot(o.x - x, o.y - y) <= radius for o in found.objects):
        return False
    return 2 * radius * solution.fov_deg()[0] / solution.width >= MOON_MIN_DEG


def draw(jpeg: bytes, annotated: Annotated, *, width: int = 3000, scores: bool = False,
         legend: list[str] | None = None) -> bytes:
    """The photo with figures, circles and labels, as a JPEG at most ``width`` px wide."""
    lines = [annotated.payload["legend"]] if legend is None else list(legend)
    with _on_disk(jpeg) as photo:
        out = draw_overlay(photo, photo.with_name("labelled.jpg"), annotated.payload["image"]["width"],
                           annotated.objects, lines, width=width, scores=scores)
        return out.read_bytes()


@contextmanager
def _on_disk(jpeg: bytes):
    """astro-id reads photos from disk only."""
    with tempfile.TemporaryDirectory(prefix="astro-rig-") as td:
        photo = Path(td) / "photo.jpg"
        photo.write_bytes(jpeg)
        yield photo
