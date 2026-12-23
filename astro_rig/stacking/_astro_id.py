"""Every astro-id import of this package. ``astro_rig.solving`` comes first: it keeps astro-id offline."""
import astro_rig.solving  # noqa: F401

from astro_id.combine import PhotoStack, Verdict

__all__ = ["PhotoStack", "Verdict"]
