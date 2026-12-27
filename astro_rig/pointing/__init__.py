"""Pure maths: no devices, no I/O, nothing else of ours.

sky: RA/Dec <-> alt/az, rise and set, rates, the Sun rule. model: mount angles <-> true angles.
plan: where to take the alignment photos. wedge: the same for a mount whose axis points at the pole. objects: what to point at.
"""
from .model import AlignmentModel, FitError, MountTarget, Point, fit
from .objects import CATALOGUE, PLANET_OBJECTS, USUAL_MAGNITUDE, Placed, SkyObject, exact, search, well_placed
from .plan import PlanError, PlanPoint, choose_points, up_and_around
from .wedge import around, nominal, turning_deg_s
from .sky import (ALT_UNCERTAINTY_DEG, SUN_EXCLUSION_DEG, AzAlt, RaDec, Site, Visibility, altaz_rates, altaz_to_radec,
                  body_altaz, body_radec, body_visibility, radec_to_altaz, separation_deg,
                  slew_sun_safe, sun_position, sun_safe, visibility, wrap180, wrap360)
