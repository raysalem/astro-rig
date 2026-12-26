"""Saved camera setups, one JSON file each, and the folder new photos go to."""
from __future__ import annotations

import io
import re
import threading
from collections import OrderedDict
from datetime import date
from pathlib import Path
from typing import Callable, Mapping, Protocol

from PIL import Image

from .worker import SessionError, plain


class SetupExists(SessionError):
    pass


class SetupFiles(Protocol):
    """camera.SetupStore: one file per setup, names and values checked."""
    def list(self) -> list[str]: ...
    def load(self, name: str) -> dict[str, str]: ...
    def save(self, name: str, settings: Mapping[str, str], overwrite: bool = False) -> None: ...


class Setups:
    """The saved setups, kept in memory so a status never reads files."""

    def __init__(self, files: SetupFiles | None):
        self._files = files
        self.known: dict[str, dict[str, str]] = {}
        self.problems: list[str] = []
        self.refresh()

    def refresh(self) -> None:
        known, problems = {}, []
        for name in self._files.list() if self._files else ():
            try:
                known[name] = dict(self._files.load(name))
            except Exception as exc:
                problems.append(plain(exc, "camera"))
        self.known, self.problems = known, problems

    def matching(self, settings: Mapping[str, str]) -> str | None:
        for name, saved in self.known.items():
            if saved and all(settings.get(k) == v for k, v in saved.items()):
                return name
        return None

    def load(self, name: str) -> dict[str, str]:
        return self._call(lambda files: dict(files.load(name)))

    def save(self, name: str, settings: Mapping[str, str], replace: bool) -> str:
        name = name.strip()
        old = next((n for n in self.known if n.lower() == name.lower()), None)     # Windows ignores case
        if old and not replace:
            raise SetupExists(f"There is already a setup called {old}.")
        name = old or name
        self._call(lambda files: files.save(name, settings, overwrite=replace))
        self.refresh()
        return name

    def _call(self, use: Callable):
        if self._files is None:
            raise SessionError("Saved setups are not in this build yet.")
        try:
            return use(self._files)
        except Exception as exc:
            raise SessionError(plain(exc, "camera")) from exc


class PhotoStore:
    """Small copies of photos for the page. An id is never used twice and stays good until drop().

    A photo that can be made again (from its file, or by drawing names on it) is only cached here.
    """

    def __init__(self, keep: int = 200, edge: int = 1600):
        self._keep, self._edge = keep, edge
        self._fixed: dict[int, bytes] = {}
        self._makers: dict[int, tuple[Callable[[], bytes], threading.Lock]] = {}
        self._cache: OrderedDict[int, bytes] = OrderedDict()
        self._next = 1
        self._lock = threading.Lock()

    def add(self, jpeg: bytes, again: Callable[[], bytes] | None = None) -> int:
        """`again` gives the same photo later; without it the small copy is kept."""
        small = self._shrink(jpeg)
        with self._lock:
            pid = self._new_id()
            if again is None:
                self._fixed[pid] = small
            else:
                self._makers[pid] = again, threading.Lock()
                self._remember(pid, small)
        return pid

    def add_lazy(self, make: Callable[[], bytes]) -> int:
        """`make` runs when the photo is first looked at. What it raises comes out of get() as a SessionError."""
        with self._lock:
            pid = self._new_id()
            self._makers[pid] = make, threading.Lock()
        return pid

    def drop(self, pid: int | None) -> None:
        with self._lock:
            for where in (self._fixed, self._makers, self._cache):
                where.pop(pid, None)

    def get(self, pid: int) -> bytes | None:
        """May take seconds: not for a thread that others wait for."""
        found, maker = self._look(pid)
        if found or not maker:
            return found
        make, once = maker
        with once:
            found, _ = self._look(pid)           # made while this one waited
            if found:
                return found
            try:
                small = self._shrink(make())
            except Exception as exc:
                raise SessionError(plain(exc, "photo")) from exc
            with self._lock:
                if pid in self._makers:
                    self._remember(pid, small)
            return small

    def _look(self, pid: int):
        with self._lock:
            if pid in self._cache:
                self._cache.move_to_end(pid)
            return self._fixed.get(pid) or self._cache.get(pid), self._makers.get(pid)

    def _new_id(self) -> int:
        pid, self._next = self._next, self._next + 1
        return pid

    def _remember(self, pid: int, small: bytes) -> None:
        self._cache[pid] = small
        while len(self._cache) > self._keep:
            self._cache.popitem(last=False)

    def _shrink(self, jpeg: bytes) -> bytes:
        try:
            with Image.open(io.BytesIO(jpeg)) as im:
                if max(im.size) <= self._edge:
                    return jpeg
                im.draft("RGB", (self._edge, self._edge))
                im.thumbnail((self._edge, self._edge))
                out = io.BytesIO()
                im.convert("RGB").save(out, "JPEG", quality=85)
                return out.getvalue()
        except (OSError, ValueError):
            return jpeg                       # not readable here; the browser may still show it


def photo_folder(folder: Path, into: str = "") -> Path:
    """Where a photo taken now is saved: one folder per day, and in it one per target of the queue."""
    return folder / date.today().isoformat() / into


def save_photo(folder: Path, name: str, jpeg: bytes, into: str = "") -> Path:
    """Write under folder/<date>/<into>/ and never over an existing file."""
    day = photo_folder(folder, into)
    day.mkdir(parents=True, exist_ok=True)
    base = Path(re.sub(r"[^\w.\-]", "_", Path(name).name) or "photo.jpg")
    for n in range(10000):
        path = day / (base.name if n == 0 else f"{base.stem}-{n}{base.suffix}")
        try:
            with open(path, "xb") as f:
                f.write(jpeg)
            return path
        except FileExistsError:
            continue
    raise SessionError(f"No free file name for {base} in {day}.")
