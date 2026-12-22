"""Saved setups: named sets of camera settings, one TOML file each in a folder."""
from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Mapping

from . import values
from .ptp import CameraError

_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 _-]{0,62}[A-Za-z0-9_-])?")
_RESERVED = {"con", "prn", "aux", "nul", *(f"{p}{n}" for p in ("com", "lpt") for n in range(10))}


class SetupError(CameraError):
    pass


def _check_name(name: str) -> str:
    if not isinstance(name, str) or not _NAME.fullmatch(name) or name.lower() in _RESERVED:
        raise SetupError(f"bad setup name {name!r}: letters, digits, space, - and _ (up to 64, starting with a "
                         "letter or digit, not ending with a space), and not a Windows device name")
    return name


def _check_settings(settings: Mapping[str, object]) -> dict[str, str]:
    """Every value checked and spelled as settings() would spell it."""
    if not settings:
        raise SetupError("a setup needs at least one setting")
    out = {}
    for key, value in settings.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)                            # written by hand without quotes
        try:
            out[key] = values.normalise(key, value)
        except ValueError as e:
            raise SetupError(str(e)) from None
    return {key: out[key] for key in values.SETTINGS if key in out}


class SetupStore:
    def __init__(self, folder: str | os.PathLike):
        self.folder = Path(folder)

    def _path(self, name: str) -> Path:
        return self.folder / f"{_check_name(name)}.toml"

    def list(self) -> list[str]:
        """Names of the setup files; files with names save() would refuse are not listed."""
        names = []
        for p in self.folder.glob("*.toml"):
            if p.is_file() and _NAME.fullmatch(p.stem) and p.stem.lower() not in _RESERVED:
                names.append(p.stem)
        return sorted(names, key=str.lower)

    def load(self, name: str) -> dict[str, str]:
        path = self._path(name)
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            raise SetupError(f"there is no setup {name!r}") from None
        except (OSError, ValueError) as e:                # ValueError: bad TOML or not UTF-8
            raise SetupError(f"setup {name!r} cannot be read: {e}") from e
        try:
            return _check_settings(data)
        except SetupError as e:
            raise SetupError(f"setup {name!r}: {e}") from None

    def save(self, name: str, settings: Mapping[str, str], overwrite: bool = False) -> None:
        path = self._path(name)
        text = "# astro-rig camera setup\n" + "".join(
            f'{key} = "{value}"\n' for key, value in _check_settings(settings).items())
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            if overwrite:                                 # replace in one step: never half a file
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, path)
            else:
                with open(path, "x", encoding="utf-8") as f:
                    f.write(text)
        except FileExistsError:
            raise SetupError(f"setup {name!r} already exists") from None
        except OSError as e:
            raise SetupError(f"setup {name!r} cannot be saved: {e}") from e

    def delete(self, name: str) -> None:
        try:
            self._path(name).unlink()
        except FileNotFoundError:
            raise SetupError(f"there is no setup {name!r}") from None
        except OSError as e:
            raise SetupError(f"setup {name!r} cannot be deleted: {e}") from e
