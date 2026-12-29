"""Saved camera setups, one JSON file each, and the folder new photos go to."""
from __future__ import annotations

import io
import os
import re
import shutil
import threading
from collections import OrderedDict
from datetime import date
from pathlib import Path
from typing import Callable, Iterable, Mapping, NamedTuple, Protocol

from PIL import Image

from .worker import SessionError, plain

PHOTO_MB, PHOTO_RAW_MB = 50, 175      # the most one photo takes: JPEGs reach 50 MB, a RAW is 61 or, uncompressed, 123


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


def check_room(folder: Path, count: int, raw: bool) -> None:
    """Refuse a sequence that would fill the disk."""
    here = next((p for p in (folder, *folder.parents) if p.exists()), folder)
    try:
        free = shutil.disk_usage(here).free / 1e9
    except OSError:
        return                                # not known; a photo that cannot be saved says so itself
    need = count * (PHOTO_RAW_MB if raw else PHOTO_MB) / 1e3
    if need > free:
        photos = f"{count} {'photo' if count == 1 else 'photos'}{' with RAW' if raw else ''}"
        raise SessionError(f"Not enough room on the disk: {photos} can take {need:.1f} GB and {free:.1f} GB is free. "
                           "Take fewer photos or make room.")


class Saved(NamedTuple):
    path: Path                 # the JPEG
    raw: Path | None
    problem: str               # why the RAW is not saved; "" when nothing is missing


def save_photo(folder: Path, name: str, jpeg: bytes, raw: bytes | None = None, raw_name: str | None = None,
               into: str = "") -> Saved:
    """Write under folder/<date>/<into>/, the RAW with the JPEG's name, and never over an existing file."""
    jpeg_name = _clean(name)
    files = [(jpeg_name.suffix, jpeg)]
    if raw is not None:
        files.append((_clean(raw_name or "").suffix if raw_name else ".ARW", raw))
    path, *rest = _save_together(photo_folder(folder, into), jpeg_name.stem, files)
    raw_path = rest[0] if rest else None
    if isinstance(path, OSError):
        if isinstance(raw_path, Path):
            raise SessionError(f"The JPEG could not be saved: {path}. The RAW is saved as {raw_path.name}.") from path
        raise path
    if isinstance(raw_path, OSError):
        return Saved(path, None, str(raw_path))
    return Saved(path, raw_path, "")


def save_parts(folder: Path, files: Iterable[tuple[str, bytes]], into: str = "") -> str:
    """Save what came of an incomplete photo. Never raises; says what became of it, for the screen."""
    groups: list[tuple[str, dict[str, bytes]]] = []       # files of the same name stay together
    for name, data in files:
        clean = _clean(name)
        group = next((g for stem, g in groups if stem == clean.stem and clean.suffix not in g), None)
        if group is None:
            groups.append((clean.stem, group := {}))
        group[clean.suffix] = data
    said = []
    for stem, group in groups:
        try:
            done = _save_together(photo_folder(folder, into), stem, list(group.items()))
        except (SessionError, OSError) as exc:
            done = [exc] * len(group)
        said += [f"{r.name} is saved." if isinstance(r, Path) else f"{stem}{suffix} could not be saved: {r}."
                 for suffix, r in zip(group, done)]
    return " ".join(said)


def _clean(name: str) -> Path:
    return Path(re.sub(r"[^\w.\-]", "_", Path(name).name) or "photo.jpg")


def _save_together(day: Path, stem: str, files: list[tuple[str, bytes]]) -> list[Path | OSError]:
    """Write files that belong together, (suffix, bytes) each, under one stem that no file has yet: two files of the
    same stem are taken for one photo. One that fails does not stop the others."""
    day.mkdir(parents=True, exist_ok=True)
    taken = {Path(name).stem.lower() for name in os.listdir(day)}
    for n in range(10000):
        free = f"{stem}-{n}" if n else stem
        if free.lower() in taken:
            continue
        done: list[Path | OSError] = []
        for suffix, data in files:
            path = day / f"{free}{suffix}"
            try:
                with open(path, "xb") as f:
                    f.write(data)
                done.append(path)
            except FileExistsError:           # another program was faster: all of them under the next name
                for mine in done:
                    _remove(mine)
                break
            except OSError as exc:
                _remove(path)                 # half a file would pass for a photo
                done.append(exc)
        else:
            return done
    raise SessionError(f"No free file name for {stem} in {day}.")


def _remove(path: Path | OSError) -> None:
    if isinstance(path, Path):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
