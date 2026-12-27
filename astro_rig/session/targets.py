"""Text a person types or pastes: a list of targets with their times, and objects of their own."""
from __future__ import annotations

import logging
import math
import re
from pathlib import Path
from typing import Callable, NamedTuple

from .worker import SessionError

log = logging.getLogger("astro_rig.session")

MAX_OWN = 200
_TIME = re.compile(r"(?:^|\s)(?:for\s+)?(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m)?$", re.IGNORECASE)
_LIST_NAME = re.compile(r"^\s*([^\W\d][^:]*):")
_NOTE = re.compile(r"\([^()]*\)")
_NOTE_TIME = re.compile(r"\d\s*(?:hours?|hrs?|h|minutes?|mins?|m)\b", re.IGNORECASE)


def parse_list(text: str, find: Callable[[str], str | None], minutes: float) -> list[tuple[str, float]]:
    """(name, minutes) of each target; `minutes` for those without a time. All or nothing: what is not understood for
    certain is refused, because the telescope goes there.

    `find` gives the name in the catalogue for a name as a person writes it. Targets stand on lines of their own or
    between commas: "M45 60", "Vega for 3 min", "M31 1.5 h". Watch lists of other programs work too:
    "clusters: M41 M47 (a note), M49".
    """
    found: list[list] = []                       # name, minutes or None
    unknown = []
    for note in _NOTE.findall(text):
        if _NOTE_TIME.search(note):
            raise SessionError(f"Write the time without brackets: {note}. Nothing was added.")
    for line in _NOTE.sub(" ", text).replace('"', " ").splitlines():
        if title := _LIST_NAME.match(line):
            if find(title[1]):                   # "M45: 60"
                line = f"{title[1]} {line[title.end():]}"
            elif not re.search(r"[\d,;]", title[1]):      # else it is no name of a list: "M31 1:30"
                line = line[title.end():]
        before = None                            # the target a time on its own belongs to: "M45, 60"
        for entry in re.split("[,;]", line):
            entry = " ".join(entry.split())
            if not entry:
                continue
            got = _entry(entry, find)
            if got and got[0][0]:
                found += got
                before = got[0] if len(got) == 1 and got[0][1] is None else None
            elif got and before:
                before[1], before = got[0][1], None
            else:
                unknown.append(entry)
    if unknown:
        raise SessionError(f"Not found: {', '.join(unknown[:8])}{' and more' if len(unknown) > 8 else ''}. Nothing was added.")
    if not found:
        raise SessionError("The list is empty.")
    return [(name, minutes if t is None else t) for name, t in found]


def _entry(entry: str, find) -> list[list] | None:
    """[[name, minutes]] ("" when it is only a time), or several names between spaces."""
    if whole := find(entry):
        return [[whole, None]]
    if time := _TIME.search(entry):
        bare, value = entry[:time.start()].strip(), float(time[1])
        value *= 60 if (time[2] or "m").lower().startswith("h") else 1
        name = find(bare)
        return [[name or "", value]] if name or not bare else None
    names = [find(word) for word in entry.split()]
    return [[n, None] for n in names] if len(names) > 1 and all(names) else None


class OwnObject(NamedTuple):
    name: str
    ra_deg: float                                # J2000
    dec_deg: float


class OwnObjects:
    """Objects the catalogue does not have, one "name, right ascension, declination" per line, kept as they were typed."""

    def __init__(self, file: Path | None = None):
        self._file, self.text, self.known = file, "", ()
        try:
            text = file.read_text(encoding="utf-8-sig", errors="replace") if file else ""
            self.text = text                     # also when it does not read: the person can correct it
            self.known = self._parse(text, lambda name: False)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, SessionError) as exc:
            log.warning("your own objects could not be read: %s", exc)

    def save(self, text: str, taken: Callable[[str], bool]) -> int:
        """How many there are now. `taken`: the catalogue has that name already."""
        known = self._parse(text, taken)
        if self._file:
            try:
                self._file.parent.mkdir(parents=True, exist_ok=True)
                fresh = self._file.with_suffix(".new")
                fresh.write_text(text, encoding="utf-8")
                fresh.replace(self._file)
            except OSError as exc:
                raise SessionError(f"The objects could not be saved: {exc}") from exc
        self.text, self.known = text, known
        return len(known)

    @staticmethod
    def _parse(text: str, taken) -> tuple[OwnObject, ...]:
        out: dict[str, OwnObject] = {}
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) != 3 or not parts[0]:
                raise SessionError(f"Line {n}: write the name, the right ascension and the declination with commas between them.")
            name, key = " ".join(parts[0].split()), "".join(c for c in parts[0].casefold() if c.isalnum())
            if len(name) > 60 or not re.search(r"[^\W\d_]", name) or re.search("[:;()\"]", name):
                raise SessionError(f"Line {n}: the name needs a letter, at most 60 characters, and none of : ; ( ) \".")
            if key in out or taken(name):
                raise SessionError(f"Line {n}: there is already an object called {name}.")
            try:
                out[key] = OwnObject(name, right_ascension(parts[1]), declination(parts[2]))
            except ValueError as exc:
                raise SessionError(f"Line {n}: {exc}") from None
        for o in out.values():                   # else "M45 60" in a list would go there, and not to M45 for 60 minutes
            time = _TIME.search(o.name)
            bare = o.name[:time.start()].strip() if time else ""
            if bare and (taken(bare) or "".join(c for c in bare.casefold() if c.isalnum()) in out):
                raise SessionError(f"\u201c{o.name}\u201d reads as {bare} with a time. Choose another name.")
        if len(out) > MAX_OWN:
            raise SessionError(f"At most {MAX_OWN} objects.")
        return tuple(out.values())


_NUMBER = r"(\d+(?:\.\d+)?)"
_MINUTE, _SECOND = r"\s*(?:m|'|\u2032)", r"\s*(?:s|\"|''|\u2033)"
_PLAIN = (rf"(\d+)\s*:\s*{_NUMBER}(?:\s*:\s*{_NUMBER})?", rf"(\d+)\s+{_NUMBER}(?:\s+{_NUMBER})?")      # 11:22:33, 11 22 33


def _parts(text: str, first: str) -> list[float] | None:
    """Two or three numbers, or one with the mark `first`. A mark in the wrong place is refused: "11h 32s"."""
    marked = (rf"{_NUMBER}\s*{first}", rf"(\d+)\s*{first}\s*{_NUMBER}(?:{_MINUTE})?",
              rf"(\d+)\s*{first}\s*(\d+)(?:{_MINUTE}\s*|\s+){_NUMBER}(?:{_SECOND})?")
    for form in (*marked, *_PLAIN):
        if m := re.fullmatch(form, text):
            n = [float(x) for x in m.groups() if x is not None]
            return None if any(x >= 60 for x in n[1:]) or any(x % 1 for x in n[:-1]) else n
    return None


def _sum(n: list[float]) -> float:
    return math.fsum(x / 60 ** i for i, x in enumerate(n))


def right_ascension(text: str) -> float:
    """Degrees from "170.6358" (degrees), "11h 22m 32.6s", "11:22:32.6" or "11 22"."""
    text = text.strip()
    if re.fullmatch(rf"{_NUMBER}\s*[d\u00b0]?", text.lower()):
        value = float(text.lower().rstrip("d\u00b0 "))
    else:
        value = _sum(_parts(text.lower(), "h") or [24]) * 15
    if value >= 360:
        raise ValueError(f"\u201c{text}\u201d is no right ascension. Write 11h 22m 32s, 11:22:32 or degrees from 0 to 360.")
    return value


def declination(text: str) -> float:
    """Degrees from "-87.3757", "-87:22:32.6" or "+61\u00b0 11\u2032 15\u2033"."""
    text = text.strip()
    sign, rest = re.fullmatch(r"([-+\u2212\u2013]?)\s*(.*)", text.lower(), re.DOTALL).groups()
    value = float(rest) if re.fullmatch(_NUMBER, rest) else _sum(_parts(rest, "[d\u00b0]") or [91])
    if value > 90:
        raise ValueError(f"\u201c{text}\u201d is no declination. Write +61\u00b0 11\u2032 15\u2033, 61:11:15 or degrees from -90 to 90.")
    return -value if sign in ("-", "\u2212", "\u2013") else value
