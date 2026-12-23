"""Dust on the sensor, from photos of different parts of the sky: a thin adapter over astro-id."""
from __future__ import annotations

import io
import logging
import threading
from dataclasses import dataclass
from typing import Sequence

from PIL import ImageDraw, ImageFont

from ._astro_id import DustCheck, Spot, open_image

log = logging.getLogger("astro_rig.dust")

__all__ = ["Dust", "check", "mark"]

MARK_EDGE, COLOUR = 1000, (255, 220, 0)
NOT_SEEN = " Haze from dirt on the front of the lens is not detected."


@dataclass(frozen=True)
class Dust:
    text: str                      # for the screen
    spots: tuple[Spot, ...] = ()   # deepest first
    enough: bool = True            # False: too few different views to say anything


STOPPED = "Dust check stopped."


def check(jpegs: Sequence[bytes], stop: threading.Event | None = None) -> Dust:
    """Takes a second or more for each photo. One that cannot be used is left out.

    `stop` is asked before each photo: once it is set, the rest is skipped and nothing is said."""
    found = DustCheck()
    for n, jpeg in enumerate(jpegs, 1):
        if stop is not None and stop.is_set():
            return Dust(STOPPED, enough=False)
        try:
            with open_image(io.BytesIO(jpeg)) as photo:
                why = found.add(photo)
        except Exception as exc:
            why = f"{type(exc).__name__}: {exc}"
        if why:
            log.info("dust check: photo %d left out, %s", n, why)
    report = found.report()
    return Dust(report.text + (NOT_SEEN if report.enough else ""), report.spots, report.enough)


def mark(jpeg: bytes, dust: Dust) -> bytes:
    """A small copy of the photo with the spots circled and numbered."""
    with open_image(io.BytesIO(jpeg)) as photo:
        photo.draft("RGB", (MARK_EDGE, MARK_EDGE))
        picture = photo.convert("RGB")
    picture.thumbnail((MARK_EDGE, MARK_EDGE))
    d, font = ImageDraw.Draw(picture), ImageFont.load_default(20)
    for n, s in enumerate(dust.spots, 1):
        x, y, r = s.x * picture.width, s.y * picture.height, max(10.0, 0.75 * s.width * picture.width)
        d.ellipse((x - r, y - r, x + r, y + r), outline=COLOUR, width=2)
        right = x + r + 32 < picture.width
        d.text((x + r + 4 if right else x - r - 4, y), str(n), fill=COLOUR, font=font, anchor="lm" if right else "rm")
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=88)
    return out.getvalue()
