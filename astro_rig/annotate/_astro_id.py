"""Every astro-id import of this package. ``astro_rig.solving`` comes first: it keeps astro-id offline."""
import astro_rig.solving  # noqa: F401

from astro_id.core.annotations import build_annotations, legend_text
from astro_id.core.glow import measure_image as measure_glow
from astro_id.core.identify import Obj, identify
from astro_id.core.image import open_image, rgb_scaled
from astro_id.core.observer import Site
from astro_id.core.overlay import draw_objects

__all__ = ["Obj", "Site", "build_annotations", "draw_objects", "identify", "legend_text", "measure_glow", "open_image",
           "rgb_scaled"]
