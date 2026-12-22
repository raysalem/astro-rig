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
    """Small copies of the latest photos for the page. An id is never used twice."""

    def __init__(self, keep: int = 60, edge: int = 1600):
        self._keep, self._edge = keep, edge
        self._items: OrderedDict[int, bytes] = OrderedDict()
        self._next = 1
        self._lock = threading.Lock()

    def add(self, jpeg: bytes) -> int:
        small = self._shrink(jpeg)
        with self._lock:
            pid, self._next = self._next, self._next + 1
            self._items[pid] = small
            while len(self._items) > self._keep:
                self._items.popitem(last=False)
        return pid

    def get(self, pid: int) -> bytes | None:
        with self._lock:
            return self._items.get(pid)

    def _shrink(self, jpeg: bytes) -> bytes:
        try:
            with Image.open(io.BytesIO(jpeg)) as im:
                im.draft("RGB", (self._edge, self._edge))
                im.thumbnail((self._edge, self._edge))
                out = io.BytesIO()
                im.convert("RGB").save(out, "JPEG", quality=85)
                return out.getvalue()
        except (OSError, ValueError):
            return jpeg                       # not readable here; the browser may still show it


def photo_folder(folder: Path) -> Path:
    """Where a photo taken now is saved: one folder per day."""
    return folder / date.today().isoformat()


def save_photo(folder: Path, name: str, jpeg: bytes) -> Path:
    """Write under folder/<date>/ and never over an existing file."""
    day = photo_folder(folder)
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
