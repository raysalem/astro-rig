"""The town near the site, from a list in the package: the site is somebody's home and is sent nowhere."""
from __future__ import annotations

import gzip
import logging
import math
from functools import lru_cache
from pathlib import Path

FILE = Path(__file__).with_name("towns.tsv.gz")      # GeoNames cities5000 (CC BY 4.0): latitude, longitude, "town, state"
FAR_KM = 40.0
KM_PER_DEG = 111.2
log = logging.getLogger("astro_rig")


@lru_cache(maxsize=1)
def _towns() -> list[tuple[float, float, str]]:
    rows = (line.split("\t") for line in gzip.decompress(FILE.read_bytes()).decode().split("\n"))
    return [(float(lat), float(lon), name) for lat, lon, name in rows]


@lru_cache(maxsize=4)
def near(lat_deg: float, lon_deg: float) -> str:
    """The nearest town, "" when none is within ``FAR_KM`` or the list cannot be read."""
    try:
        east = math.cos(math.radians(lat_deg))

        def km(town) -> float:
            return KM_PER_DEG * math.hypot(town[0] - lat_deg, ((town[1] - lon_deg + 180) % 360 - 180) * east)
        best = min(_towns(), key=km)
        return best[2] if km(best) <= FAR_KM else ""
    except (OSError, ValueError, EOFError) as exc:
        log.warning("The list of towns could not be read (%s)", type(exc).__name__)
        return ""
