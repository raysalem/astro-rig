"""Every astro-id import of this package, and what the app changes in astro-id at run time.

astro-id (vendor/astro-id, never edited here) may download catalogues and may upload a photo to astrometry.net. At the
telescope neither may happen, so the three functions that can reach the network are replaced in this process when this
module is imported; no option or environment variable brings them back.
"""
from __future__ import annotations

import functools
from dataclasses import dataclass
from pathlib import Path

from astro_id import data
from astro_id import solve as engine
from astro_id.imageio import ExifInfo, read_exif

__all__ = ["ExifInfo", "data", "engine", "read_exif"]


@dataclass(frozen=True)
class DataFile:
    name: str
    used_for: str
    source: str
    size: str                      # approximate


HIPPARCOS = DataFile("hip_main.dat", "checking every solve, and the positions of named stars", data.HIP_URLS[1], "53 MB")
NAMING = (
    HIPPARCOS,
    DataFile("de421.bsp", "Sun, Moon and planets", "https://ssd.jpl.nasa.gov/ftp/eph/planets/bsp/de421.bsp", "17 MB"),
    DataFile("IAU-CSN.txt", "star names", data.IAU_NAMES_URL, "under 1 MB"),
    DataFile("constellationship.fab", "constellation figures", data.CONSTELLATION_LINES_URL, "9 KB"),
    DataFile("NGC.csv", "deep-sky objects", data.OPENNGC_URLS["NGC.csv"], "4 MB"),
    DataFile("addendum.csv", "deep-sky objects", data.OPENNGC_URLS["addendum.csv"], "17 KB"),
)


class MissingData(RuntimeError):
    """Catalogue files that must be on this computer are not there."""

    def __init__(self, files, folder: Path):
        self.files, self.folder = tuple(files), folder
        super().__init__(f"catalogue files missing in {folder}: " + ", ".join(f.name for f in self.files))


def missing(files) -> list[DataFile]:
    folder = data.cache_dir()

    def there(f: DataFile) -> bool:
        names = (f.name, "hipparcos.npz") if f is HIPPARCOS else (f.name,)   # .npz: astro-id's parsed copy
        return any((folder / n).is_file() and (folder / n).stat().st_size for n in names)
    return [f for f in files if not there(f)]


def require(files) -> None:
    gone = missing(files)
    if gone:
        raise MissingData(gone, data.cache_dir())


def _no_download(urls, dest: Path, timeout: int = 0) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    raise MissingData([f for f in NAMING if f.name == dest.name] or [DataFile(dest.name, "", "", "")], dest.parent)


def _no_upload(*_args, **_kw):
    raise RuntimeError("astro-rig never uploads a photo")


_load_ephemeris = data.ephemeris


@functools.wraps(_load_ephemeris)
def _local_ephemeris():
    require([f for f in NAMING if f.name == "de421.bsp"])   # Skyfield's loader would download it
    return _load_ephemeris()


def lives_in(module, *names: str) -> None:
    """The swaps below work only in the module whose code looks the names up. If astro-id moves that code and keeps
    this module as an alias, they would do nothing and the network guard would be gone without a sign: refuse."""
    for name in names:
        if getattr(module, name).__globals__ is not vars(module):
            raise ImportError(f"{module.__name__}.{name} moved inside astro-id: update {__name__}")


lives_in(engine, "solve_image", "solve_with_astap", "solve_coarse_fine", "_verify")
lives_in(data, "parse_iau_csn", "_download", "cache_dir")
data._download = _no_download
data.ephemeris = _local_ephemeris
engine.solve_with_astrometry_net = _no_upload
