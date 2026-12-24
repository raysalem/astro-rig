"""Settings as a person writes them <-> the codes the Sony body uses. Pure.

SETTINGS lists the settings in the order they are applied (SonyCamera._apply has one exception). `code_for` raises ValueError
for text it cannot express; `text_for` returns None for a code with no text form.
"""
from __future__ import annotations

from typing import Callable, NamedTuple

from . import ptp

ISO_AUTO = 0xFFFFFF
WHITE_BALANCE = {"auto": 2, "daylight": 4, "tungsten": 6}
FOCUS = {"mf": 1, "af-s": 2, "af-c": 0x8004, "af-a": 0x8005}
SIZE = {"L": 1, "M": 2, "S": 3}          # UNVERIFIED: M = 2 is presumed; L = 1 and S = 3 are measured
FORMAT = {"raw": 1, "raw+jpeg": 2, "jpeg": 3}
QUALITY = {"extra fine": 1, "fine": 2, "standard": 3}


def iso_code(text: str) -> int:
    if text.strip().lower() == "auto":
        return ISO_AUTO
    n = int(text)
    if not 50 <= n <= 102400:
        raise ValueError(f"ISO {n} out of range")
    return n


def iso_text(code: int) -> str | None:
    if code == ISO_AUTO:
        return "auto"
    return str(code) if 50 <= code <= 102400 else None


SHUTTER_UNKNOWN = 0xFFFFFFFF            # what a body reports while it is still starting


def shutter_code(text: str) -> int:
    """'1/250' -> 1<<16 | 250; seconds ('2', '0.5') -> tenths over 10."""
    if "/" in text:
        num, den = (int(x) for x in text.split("/"))
    else:
        tenths = float(text) * 10
        num, den = round(tenths), 10
        if abs(tenths - num) > 1e-6:                      # never expose for a different time than asked
            raise ValueError("seconds go in steps of 0.1; use the 1/4 form for fractions")
    if not (0 < num <= 0xFFFF and 0 < den <= 0xFFFF and num / den <= 30):   # 30 s: longest timed shutter
        raise ValueError(f"shutter {text} out of range")
    return num << 16 | den


def shutter_text(code: int) -> str | None:
    num, den = code >> 16, code & 0xFFFF
    if code == SHUTTER_UNKNOWN or not (num and den and num / den <= 30):      # bulb and unknown have no text
        return None
    if den in (1, 10) and (num, den) != (1, 10):
        return f"{num / den:g}"
    return f"{num}/{den}"


def exposure_seconds(code: object) -> float:
    """Seconds for a 0xD20D value; 0 if unknown or bulb."""
    if not isinstance(code, int) or code == SHUTTER_UNKNOWN or not code & 0xFFFF:
        return 0.0
    return (code >> 16) / (code & 0xFFFF)


def fnumber_code(text: str) -> int:
    n = round(float(text) * 100)
    if not 50 <= n <= 6400:
        raise ValueError(f"f-number {text} out of range")
    return n


def fnumber_text(code: int) -> str | None:
    return f"{code / 100:g}" if 50 <= code <= 6400 else None


def _table(table: dict[str, int]) -> tuple[Callable[[str], int], Callable[[int], str | None]]:
    by_lower = {name.lower(): code for name, code in table.items()}
    names = {code: name for name, code in table.items()}

    def code_of(text: str) -> int:
        try:
            return by_lower[text.strip().lower()]
        except KeyError:
            raise ValueError(f"use one of {', '.join(table)}") from None
    return code_of, names.get


class Setting(NamedTuple):
    name: str
    prop: int
    parse: Callable[[str], int]
    format: Callable[[int], str | None]


SETTINGS: dict[str, Setting] = {s.name: s for s in (
    Setting("focus", ptp.DPC_FOCUS_MODE, *_table(FOCUS)),
    Setting("iso", ptp.DPC_ISO, iso_code, iso_text),
    Setting("shutter", ptp.DPC_SHUTTER_SPEED, shutter_code, shutter_text),
    Setting("fnumber", ptp.DPC_FNUMBER, fnumber_code, fnumber_text),
    Setting("wb", ptp.DPC_WHITE_BALANCE, *_table(WHITE_BALANCE)),
    Setting("format", ptp.DPC_FILE_TYPE, *_table(FORMAT)),
    Setting("quality", ptp.DPC_JPEG_QUALITY, *_table(QUALITY)),
    Setting("size", ptp.DPC_IMAGE_SIZE, *_table(SIZE)),
)}


def code_for(name: str, text: str) -> int:
    if name not in SETTINGS:
        raise ValueError(f"unknown setting {name!r}; known: {', '.join(SETTINGS)}")
    if not isinstance(text, str):
        raise ValueError(f"{name}: give the value as text")
    try:
        return SETTINGS[name].parse(text)
    except (ValueError, OverflowError) as e:
        raise ValueError(f"{name}: bad value {text!r}: {e}") from None


def text_for(name: str, code: object) -> str | None:
    return SETTINGS[name].format(code) if isinstance(code, int) else None


def normalise(name: str, text: str) -> str:
    """The one spelling of a value, as settings() would return it."""
    return text_for(name, code_for(name, text))
