"""Every astro-id import of this package. ``astro_rig.solving`` comes first: it keeps astro-id offline."""
import astro_rig.solving  # noqa: F401

from astro_id import data
from astro_id import identify as _identify
from astro_id.annotations import build_annotations, legend_text
from astro_id.config import Site
from astro_id.glow import measure as measure_glow
from astro_id.identify import Obj, identify
from astro_id.overlay import draw_overlay

if _identify.data is not data or identify.__globals__ is not vars(_identify):   # else the network guard misses it
    raise ImportError(f"astro-id moved its naming code: update {__name__}")

__all__ = ["Obj", "Site", "build_annotations", "draw_overlay", "identify", "legend_text", "measure_glow"]
