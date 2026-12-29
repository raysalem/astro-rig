"""Every astro-id import of this package. ``astro_rig.solving`` comes first: it keeps astro-id offline."""
import astro_rig.solving  # noqa: F401

from astro_id.core.image import open_image
from astro_id.dust import DustCheck, Spot

__all__ = ["DustCheck", "Spot", "open_image"]
