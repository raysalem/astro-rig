"""Every astro-id import of this package, and what the app changes in astro-id at run time.

Only ``astro_id.core`` is used for solving: it has no network code and asks a "fetcher" for a missing catalogue file. The
application parts of astro-id (vendor/astro-id, never edited here) set one that downloads; here it is one that refuses.
Importing such a part (``astro_id.catalogs``) would undo that, so ``tests/test_layers.py`` checks that none is loaded.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from astro_id.core import data
from astro_id.core import image as pixels
from astro_id.core import solve as engine
from astro_id.imageio import ExifInfo, read_exif

__all__ = ["ExifInfo", "data", "engine", "pixels", "read_exif"]


@dataclass(frozen=True)
class DataFile:
    name: str
    used_for: str
    source: str
    size: str                      # approximate


HIPPARCOS = DataFile("hip_main.dat", "checking every solve, and the positions of named stars", data.HIP_URLS[1], "53 MB")
NAMING = (
    HIPPARCOS,
    DataFile("de421.bsp", "Sun, Moon and planets", data.EPHEMERIS_URL, "17 MB"),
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


def _no_download(_urls, dest: Path) -> Path:
    """astro-id asks for a file that is absent or damaged."""
    raise MissingData([f for f in NAMING if f.name == dest.name] or [DataFile(dest.name, "", "", "")], dest.parent)


data.set_fetcher(_no_download)
