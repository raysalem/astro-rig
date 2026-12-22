"""Solved photo -> named objects, labels and a labelled picture: a thin adapter over astro-id."""
from __future__ import annotations

import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from astro_rig.solving import NAMING, DataFile, MissingData, missing, require

from ._astro_id import Obj, Site, build_annotations, draw_overlay, identify, legend_text, measure_glow

__all__ = ["Annotated", "DataFile", "MissingData", "Site", "annotate", "draw", "missing_files"]


@dataclass(frozen=True)
class Annotated:
    payload: dict                  # astro-id annotation payload v1 (vendor/astro-id/ANNOTATIONS.md)
    objects: list[Obj] = field(repr=False)
    clock_wrong: bool = False      # the solved field was below the horizon at this time and site
    best_fit_time: datetime | None = None   # when the Moon or a planet fits the photo, if that is not ``when``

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
    ``clock_confirmed`` False the bodies whose place rests on the clock alone are held (drawn, not tagged). ``jpeg``,
    the same photo, lets glowing objects (M42, M31) count as seen; without it they are only predicted."""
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
    return Annotated(build_annotations(found.objects, solution, solution.width, solution.height, legend),
                     found.objects, bool(found.sky and found.sky["below_horizon"]), best)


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
