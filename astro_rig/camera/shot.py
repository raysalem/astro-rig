"""The files of one shot and what its own data (EXIF) says about it."""
from __future__ import annotations

import io
import math
from dataclasses import dataclass, field

from PIL import Image

EXIF_IFD = 0x8769


@dataclass(frozen=True)
class Shot:
    jpeg: bytes
    name: str
    lens: str | None = None
    focal_mm: float | None = None
    fnumber: float | None = None
    exposure_s: float | None = None
    iso: int | None = None
    taken_at: str | None = None          # camera clock, ISO 8601
    raw: bytes | None = field(default=None, repr=False)      # the RAW file of the same shot, about 61 MB
    raw_name: str | None = None


def _positive(value: object) -> float | None:
    """A rational from EXIF; None for missing, zero (no electronic lens) or 0/0."""
    try:
        f = float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def _text(value: object) -> str | None:
    s = value.strip("\x00 ") if isinstance(value, str) else ""
    return s if s.strip("-") else None                  # "----": no lens reported


def _taken_at(when: object, offset: object) -> str | None:
    s = _text(when)
    if not s or len(s) < 19 or s.startswith("0000"):
        return None
    return s[:10].replace(":", "-") + "T" + s[11:19] + (_text(offset) or "")


def read_shot(jpeg: bytes, name: str, raw: bytes | None = None, raw_name: str | None = None) -> Shot:
    """A photo that cannot be read still comes back, with every value None."""
    try:
        with Image.open(io.BytesIO(jpeg)) as img:        # reads the header only
            tags = dict(img.getexif().get_ifd(EXIF_IFD))
    except Exception:                                    # noqa: BLE001 (never lose a downloaded photo)
        tags = {}
    iso = tags.get(0x8827)
    if isinstance(iso, tuple):
        iso = iso[0] if iso else None
    if iso == 65535:                                     # the old tag saturates; the real value is here
        iso = tags.get(0x8832)
    return Shot(jpeg, name,
                lens=_text(tags.get(0xA434)),
                focal_mm=_positive(tags.get(0x920A)),
                fnumber=_positive(tags.get(0x829D)),
                exposure_s=_positive(tags.get(0x829A)),
                iso=iso if isinstance(iso, int) and iso > 0 else None,
                taken_at=_taken_at(tags.get(0x9003), tags.get(0x9011)),
                raw=raw, raw_name=raw_name)
