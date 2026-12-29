"""A small built-in catalogue, search, and "what is well placed now".

Sources (fetched 2026-12-21), coordinates J2000:
- Deep sky: OpenNGC (github.com/mattiaverga/OpenNGC), (c) Mattia Verga, licence CC-BY-SA-4.0; the
  table below that comes from it is under that licence. Position, size (major axis) and V
  magnitude are OpenNGC's; common names added here.
- Stars: the Hipparcos-based (XHIP) data of d3-celestial (github.com/ofrohn/d3-celestial, BSD-3).
- Check: every deep-sky position was compared with d3-celestial's and kept only if they agree to
  within 3 arcmin, or 15 % of the object's size up to 12 arcmin. Left out for failing that, or for
  having no second source: M102, NGC 281, NGC 2237, NGC 4565, NGC 7000, IC 405 and the Large
  Magellanic Cloud.

Star positions ignore proper motion (under 1 arcmin by 2050 for these). Planets and the Moon come
from astropy's built-in ephemeris (no download; good to about an arcminute, enough to centre by GoTo
and solve, not for astrometry).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence

from .sky import (PLANETS, SUN_EXCLUSION_DEG, Site, body_altaz, body_radec, radecs_to_altaz,
                  sun_position, sun_safe)


@dataclass(frozen=True)
class SkyObject:
    name: str                    # "M31", "NGC7293", "Sirius", "Jupiter"
    common: str                  # "Andromeda Galaxy", or ""
    kind: str
    ra_deg: float | None         # None for planets: they move, use position()
    dec_deg: float | None
    size_arcmin: float | None
    magnitude: float | None

    def position(self, site: Site, when: datetime) -> tuple[float, float]:
        """J2000 (ra, dec) now."""
        if self.ra_deg is None:
            return tuple(body_radec(self.name, site, when))
        return self.ra_deg, self.dec_deg


@dataclass(frozen=True)
class Placed:
    obj: SkyObject
    az_deg: float
    alt_deg: float
    rising: bool


_ROWS = (
    ('M1', 'Crab Nebula', 'supernova remnant', 83.6332, 22.0145, 8.0, 8.4),
    ('M2', '', 'globular cluster', 323.3625, -0.8233, 8.4, 6.25),
    ('M3', '', 'globular cluster', 205.5468, 28.3754, 16.2, 6.39),
    ('M4', '', 'globular cluster', 245.8975, -26.5255, 28.2, 5.4),
    ('M5', '', 'globular cluster', 229.6406, 2.0827, 15.0, 5.95),
    ('M6', '', 'open cluster', 265.0865, -32.2542, 15.6, 4.2),
    ('M7', '', 'open cluster', 268.4632, -34.7928, 22.2, 3.3),
    ('M8', 'Lagoon Nebula', 'nebula', 270.922, -24.3802, 45.0, 5.8),
    ('M9', '', 'globular cluster', 259.7991, -18.5162, 6.9, 8.42),
    ('M10', '', 'globular cluster', 254.2875, -4.0993, 9.3, 4.98),
    ('M11', 'Wild Duck Cluster', 'open cluster', 282.775, -6.27, 9.0, 5.8),
    ('M12', '', 'globular cluster', 251.8105, -1.9478, 11.1, 6.07),
    ('M13', 'Hercules Cluster', 'globular cluster', 250.4235, 36.4613, 16.5, 5.8),
    ('M14', '', 'globular cluster', 264.4007, -3.2459, 9.9, 5.73),
    ('M15', '', 'globular cluster', 322.4932, 12.1668, 11.1, 6.3),
    ('M16', 'Eagle Nebula', 'nebula', 274.7007, -13.8072, 120.0, 6.0),
    ('M17', 'Omega Nebula', 'nebula', 275.1963, -16.1715, 12.6, 7.0),
    ('M18', '', 'open cluster', 274.9937, -17.102, 6.0, 6.9),
    ('M19', '', 'globular cluster', 255.657, -26.2679, 7.5, 5.57),
    ('M20', 'Trifid Nebula', 'nebula', 270.6755, -22.9719, 28.0, 8.5),
    ('M21', '', 'open cluster', 271.056, -22.4901, 6.0, 5.9),
    ('M22', '', 'globular cluster', 279.1008, -23.9034, 12.6, 5.1),
    ('M23', '', 'open cluster', 269.2699, -18.9853, 16.8, 5.5),
    ('M24', 'Sagittarius Star Cloud', 'star cloud', 274.2338, -18.5146, 120.0, 4.5),
    ('M25', '', 'open cluster', 277.9449, -19.1149, 14.1, 4.6),
    ('M26', '', 'open cluster', 281.3278, -9.3836, 6.0, 8.87),
    ('M27', 'Dumbbell Nebula', 'planetary nebula', 299.9016, 22.721, 6.7, 7.4),
    ('M28', '', 'globular cluster', 276.137, -24.8698, 5.1, 6.9),
    ('M29', '', 'open cluster', 305.9907, 38.5077, 3.6, 6.6),
    ('M30', '', 'globular cluster', 325.0918, -23.1791, 9.0, 7.1),
    ('M31', 'Andromeda Galaxy', 'galaxy', 10.6848, 41.2691, 177.83, 3.44),
    ('M32', '', 'galaxy', 10.6743, 40.8653, 7.74, 8.13),
    ('M33', 'Triangulum Galaxy', 'galaxy', 23.462, 30.6602, 62.09, 5.79),
    ('M34', '', 'open cluster', 40.5308, 42.7461, 22.5, 5.2),
    ('M35', '', 'open cluster', 92.2711, 24.3386, 24.0, None),
    ('M36', '', 'open cluster', 84.0739, 34.1407, 7.2, 6.0),
    ('M37', '', 'open cluster', 88.0765, 32.553, 11.4, 5.6),
    ('M38', '', 'open cluster', 82.177, 35.8549, 9.6, 6.4),
    ('M39', '', 'open cluster', 322.9513, 48.4382, 19.5, 4.6),
    ('M40', '', 'double star', 185.5671, 58.0844, None, 8.0),
    ('M41', '', 'open cluster', 101.4998, -20.7542, 12.0, 4.5),
    ('M42', 'Orion Nebula', 'cluster with nebula', 83.8187, -5.3897, 90.0, 4.0),
    ('M43', '', 'nebula', 83.8807, -5.2675, 20.0, 9.0),
    ('M44', 'Beehive Cluster', 'open cluster', 130.0925, 19.6721, 108.6, 3.1),
    ('M45', 'Pleiades', 'open cluster', 56.8692, 24.1053, 150.0, 1.2),
    ('M46', '', 'open cluster', 115.4451, -14.81, 21.0, 6.1),
    ('M47', '', 'open cluster', 114.1459, -14.4826, 19.8, 4.4),
    ('M48', '', 'open cluster', 123.4299, -5.7504, 28.2, 5.8),
    ('M49', '', 'galaxy', 187.4448, 8.0005, 10.21, 8.28),
    ('M50', '', 'open cluster', 105.6686, -8.364, 14.1, 5.9),
    ('M51', 'Whirlpool Galaxy', 'galaxy', 202.4696, 47.1952, 13.71, 8.36),
    ('M52', '', 'open cluster', 351.2017, 61.5932, 9.9, 6.9),
    ('M53', '', 'globular cluster', 198.2301, 18.1691, 9.0, 7.79),
    ('M54', '', 'globular cluster', 283.7636, -30.4785, 5.1, 7.7),
    ('M55', '', 'globular cluster', 294.9975, -30.9621, 12.0, 6.49),
    ('M56', '', 'globular cluster', 289.148, 30.1845, 5.8, 8.4),
    ('M57', 'Ring Nebula', 'planetary nebula', 283.3959, 33.0286, 1.27, 8.8),
    ('M58', '', 'galaxy', 189.4313, 11.8182, 5.01, 10.3),
    ('M59', '', 'galaxy', 190.5093, 11.647, 4.55, 9.56),
    ('M60', '', 'galaxy', 190.9166, 11.5527, 6.78, 8.79),
    ('M61', '', 'galaxy', 185.4787, 4.4736, 6.89, 10.25),
    ('M62', '', 'globular cluster', 255.3025, -30.1124, 7.8, 6.45),
    ('M63', 'Sunflower Galaxy', 'galaxy', 198.9555, 42.0293, 11.83, 8.61),
    ('M64', 'Black Eye Galaxy', 'galaxy', 194.1818, 21.683, 10.52, 8.52),
    ('M65', '', 'galaxy', 169.733, 13.0924, 7.64, 9.32),
    ('M66', '', 'galaxy', 170.0623, 12.9915, 10.28, 8.92),
    ('M67', '', 'open cluster', 132.8339, 11.8119, 33.0, 6.9),
    ('M68', '', 'globular cluster', 189.8667, -26.743, 6.6, 7.96),
    ('M69', '', 'globular cluster', 277.8468, -32.348, 5.7, 7.64),
    ('M70', '', 'globular cluster', 280.8027, -32.2919, 6.6, 7.87),
    ('M71', '', 'globular cluster', 298.4421, 18.7784, 6.9, 8.19),
    ('M72', '', 'globular cluster', 313.3663, -12.5371, 4.5, 8.96),
    ('M73', '', 'asterism', 314.7332, -12.6355, None, 8.9),
    ('M74', '', 'galaxy', 24.174, 15.7837, 9.89, 9.31),
    ('M75', '', 'globular cluster', 301.5202, -21.9222, 3.6, 8.26),
    ('M76', 'Little Dumbbell Nebula', 'planetary nebula', 25.582, 51.5755, 1.12, 10.1),
    ('M77', '', 'galaxy', 40.6696, -0.0133, 6.11, 9.29),
    ('M78', '', 'nebula', 86.6909, 0.0793, 4.5, 8.0),
    ('M79', '', 'globular cluster', 81.0441, -24.5242, 7.2, 8.16),
    ('M80', '', 'globular cluster', 244.2605, -22.9751, 5.7, 7.3),
    ('M81', "Bode's Galaxy", 'galaxy', 148.8882, 69.0653, 21.63, 6.92),
    ('M82', 'Cigar Galaxy', 'galaxy', 148.9697, 69.6794, 10.99, 8.3),
    ('M83', 'Southern Pinwheel', 'galaxy', 204.254, -29.8654, 13.61, 7.21),
    ('M84', '', 'galaxy', 186.2656, 12.887, 7.41, 9.79),
    ('M85', '', 'galaxy', 186.3505, 18.1915, 6.95, 9.05),
    ('M86', '', 'galaxy', 186.5489, 12.9462, 11.53, 8.86),
    ('M87', '', 'galaxy', 187.7059, 12.3911, 7.11, 9.0),
    ('M88', '', 'galaxy', 187.9965, 14.4204, 8.65, 10.33),
    ('M89', '', 'galaxy', 188.9159, 12.5563, 8.13, 10.08),
    ('M90', '', 'galaxy', 189.2075, 13.1629, 9.12, 9.54),
    ('M91', '', 'galaxy', 188.8602, 14.4963, 5.55, 10.96),
    ('M92', '', 'globular cluster', 259.2803, 43.1365, 14.4, 6.52),
    ('M93', '', 'open cluster', 116.1218, -23.8531, 15.0, 6.2),
    ('M94', '', 'galaxy', 192.7211, 41.1204, 7.74, 8.24),
    ('M95', '', 'galaxy', 160.9904, 11.7038, 7.23, 9.77),
    ('M96', '', 'galaxy', 161.6906, 11.8199, 8.26, 9.21),
    ('M97', 'Owl Nebula', 'planetary nebula', 168.6988, 55.019, 3.58, 9.9),
    ('M98', '', 'galaxy', 183.4512, 14.9003, 11.04, 10.84),
    ('M99', '', 'galaxy', 184.7067, 14.4165, 5.04, 9.84),
    ('M100', '', 'galaxy', 185.7285, 15.8218, 6.1, 9.47),
    ('M101', 'Pinwheel Galaxy', 'galaxy', 210.8023, 54.3489, 23.99, 7.9),
    ('M103', '', 'open cluster', 23.3409, 60.658, 4.5, 7.4),
    ('M104', 'Sombrero Galaxy', 'galaxy', 189.9976, -11.6231, 8.45, 8.59),
    ('M105', '', 'galaxy', 161.9566, 12.5816, 4.89, 9.27),
    ('M106', '', 'galaxy', 184.7396, 47.304, 16.98, 9.29),
    ('M107', '', 'globular cluster', 248.133, -13.0536, 7.8, 7.93),
    ('M108', '', 'galaxy', 167.879, 55.6741, 3.98, 10.05),
    ('M109', '', 'galaxy', 179.3999, 53.3745, 8.07, 9.88),
    ('M110', '', 'galaxy', 10.092, 41.6853, 16.22, 8.15),
    ('IC5070', 'Pelican Nebula', 'nebula', 312.753, 44.4015, 60.0, None),
    ('NGC6992', 'Eastern Veil Nebula', 'supernova remnant', 314.0795, 31.7428, 60.0, None),
    ('NGC6960', 'Western Veil Nebula', 'supernova remnant', 311.4924, 30.5951, 210.0, None),
    ('NGC7293', 'Helix Nebula', 'planetary nebula', 337.4107, -20.8373, 16.33, 7.3),
    ('NGC253', 'Sculptor Galaxy', 'galaxy', 11.888, -25.2882, 26.79, 11.11),
    ('NGC869', 'Double Cluster (h Persei)', 'open cluster', 34.744, 57.1172, 14.4, 3.7),
    ('NGC884', 'Double Cluster (chi Persei)', 'open cluster', 35.6337, 57.1441, 10.5, 3.8),
    ('NGC891', '', 'galaxy', 35.6392, 42.3491, 13.03, 10.01),
    ('NGC2024', 'Flame Nebula', 'nebula', 85.4274, -1.8563, 30.0, None),
    ('IC434', 'Horsehead Nebula region', 'nebula', 85.2537, -2.4538, 90.0, None),
    ('B33', 'Horsehead Nebula', 'dark nebula', 85.2458, -2.4583, 6.0, None),
    ('NGC7331', '', 'galaxy', 339.2667, 34.4155, 9.27, 9.41),
    ('NGC2392', 'Eskimo Nebula', 'planetary nebula', 112.2948, 20.9118, 0.86, 9.61),
    ('NGC6543', "Cat's Eye Nebula", 'planetary nebula', 269.6391, 66.6332, 0.9, 9.01),
    ('NGC3242', 'Ghost of Jupiter', 'planetary nebula', 156.192, -18.6422, 0.42, 7.7),
    ('NGC7009', 'Saturn Nebula', 'planetary nebula', 316.045, -11.3632, 0.7, 8.0),
    ('NGC4631', 'Whale Galaxy', 'galaxy', 190.5334, 32.5415, 14.45, 9.24),
    ('NGC2903', '', 'galaxy', 143.0421, 21.5008, 11.94, 8.91),
    ('NGC6946', 'Fireworks Galaxy', 'galaxy', 308.718, 60.1539, 11.4, 9.05),
    ('IC1805', 'Heart Nebula', 'cluster with nebula', 38.173, 61.4569, 60.0, 6.5),
    ('IC1848', 'Soul Nebula', 'cluster with nebula', 42.7941, 60.4025, 40.0, 6.5),
    ('IC1396', "Elephant's Trunk region", 'cluster with nebula', 324.7401, 57.4891, 14.0, None),
    ('NGC7635', 'Bubble Nebula', 'nebula', 350.19, 61.2124, 15.0, None),
    ('NGC6888', 'Crescent Nebula', 'nebula', 303.0273, 38.3549, 20.0, None),
    ('NGC1499', 'California Nebula', 'nebula', 60.8101, 36.3675, 160.0, None),
    ('NGC5139', 'Omega Centauri', 'globular cluster', 201.6912, -47.4769, 27.0, 5.33),
    ('NGC104', '47 Tucanae', 'globular cluster', 6.0223, -72.0814, 31.8, 4.09),
    ('NGC3372', 'Carina Nebula', 'nebula', 161.2855, -59.8667, 120.0, None),
    ('NGC4755', 'Jewel Box', 'open cluster', 193.4045, -60.3563, 7.8, None),
    ('NGC5128', 'Centaurus A', 'galaxy', 201.3651, -43.0191, 25.88, 7.22),
    ('NGC2070', 'Tarantula Nebula', 'nebula', 84.6765, -69.1009, 16.0, 7.25),
    ('NGC292', 'Small Magellanic Cloud', 'galaxy', 13.1866, -72.8286, 299.92, 2.3),
    ('NGC752', '', 'open cluster', 29.3951, 37.8334, 39.0, 5.7),
    ('NGC7789', "Caroline's Rose", 'open cluster', 359.3503, 56.7083, 14.4, 6.7),
    ('NGC457', 'Owl Cluster', 'open cluster', 19.886, 58.2907, 7.8, 6.4),
    ('NGC2264', 'Christmas Tree Cluster', 'cluster with nebula', 100.2427, 9.8955, 11.4, 3.9),
    ('NGC6826', 'Blinking Planetary', 'planetary nebula', 296.2005, 50.525, 0.42, 9.44),
    ('NGC7662', 'Blue Snowball', 'planetary nebula', 351.4746, 42.5349, 0.28, 8.3),
    ('Sirius', '', 'star', 101.2872, -16.7161, None, -1.44),
    ('Canopus', '', 'star', 95.988, -52.6957, None, -0.62),
    ('Arcturus', '', 'star', 213.9153, 19.1824, None, -0.05),
    ('Vega', '', 'star', 279.2347, 38.7837, None, 0.03),
    ('Capella', '', 'star', 79.1723, 45.998, None, 0.08),
    ('Rigel', '', 'star', 78.6345, -8.2016, None, 0.18),
    ('Procyon', '', 'star', 114.8255, 5.225, None, 0.4),
    ('Betelgeuse', '', 'star', 88.7929, 7.4071, None, 0.45),
    ('Achernar', '', 'star', 24.4285, -57.2368, None, 0.45),
    ('Hadar', '', 'star', 210.9559, -60.373, None, 0.61),
    ('Altair', '', 'star', 297.6958, 8.8683, None, 0.76),
    ('Acrux', '', 'star', 186.6496, -63.0991, None, 0.77),
    ('Aldebaran', '', 'star', 68.9802, 16.5093, None, 0.87),
    ('Antares', '', 'star', 247.3519, -26.432, None, 1.06),
    ('Spica', '', 'star', 201.2982, -11.1613, None, 0.98),
    ('Pollux', '', 'star', 116.329, 28.0262, None, 1.16),
    ('Fomalhaut', '', 'star', 344.4127, -29.6222, None, 1.17),
    ('Deneb', '', 'star', 310.358, 45.2803, None, 1.25),
    ('Mimosa', '', 'star', 191.9303, -59.6888, None, 1.25),
    ('Regulus', '', 'star', 152.093, 11.9672, None, 1.36),
    ('Castor', '', 'star', 113.6494, 31.8883, None, 1.58),
    ('Bellatrix', '', 'star', 81.2828, 6.3497, None, 1.64),
    ('Alnilam', '', 'star', 84.0534, -1.2019, None, 1.69),
    ('Dubhe', '', 'star', 165.932, 61.751, None, 1.81),
    ('Alkaid', '', 'star', 206.8852, 49.3133, None, 1.85),
    ('Polaris', '', 'star', 37.9545, 89.2641, None, 1.97),
    ('Mizar', '', 'star', 200.9814, 54.9254, None, 2.23),
    ('Albireo', '', 'star', 292.6803, 27.9597, None, 3.05),
    ('Alphard', '', 'star', 141.8968, -8.6586, None, 1.99),
    ('Hamal', '', 'star', 31.7934, 23.4624, None, 2.01),
    ('Diphda', '', 'star', 10.8974, -17.9866, None, 2.04),
    ('Nunki', '', 'star', 283.8164, -26.2967, None, 2.05),
    ('Alpheratz', '', 'star', 2.0969, 29.0904, None, 2.07),
    ('Alphecca', '', 'star', 233.672, 26.7147, None, 2.22),
    ('Rasalhague', '', 'star', 263.7336, 12.56, None, 2.08),
    ('Peacock', '', 'star', 306.4119, -56.7351, None, 1.94),
    ('Alnair', '', 'star', 332.0583, -46.961, None, 1.73),
    ('Rigil Kentaurus', 'Alpha Centauri', 'star', 219.9021, -60.834, None, -0.01),
)

CATALOGUE: tuple[SkyObject, ...] = tuple(SkyObject(*row) for row in _ROWS)
PLANET_OBJECTS: tuple[SkyObject, ...] = tuple(
    SkyObject(p.capitalize(), "", "moon" if p == "moon" else "planet", None, None, None, None)
    for p in PLANETS)

# Their brightness changes; about what they usually have. Only to show and to sort out, never to decide.
USUAL_MAGNITUDE = {"Moon": -11.0, "Mercury": 0.0, "Venus": -4.0, "Mars": 0.5, "Jupiter": -2.3, "Saturn": 0.7, "Uranus": 5.7, "Neptune": 7.8}


def _norm(text: str) -> str:
    return "".join(c for c in text.lower() if c.isalnum())


def search(text: str, limit: int = 20, extra: Sequence[SkyObject] = ()) -> list[SkyObject]:
    """By designation or common name, case and spaces ignored. Exact matches first, then names
    that start with the text, then names that contain it. `extra`: objects to look through besides the catalogue."""
    want = _norm(text)
    if not want:
        return []
    ranked = []
    for i, obj in enumerate((*PLANET_OBJECTS, *CATALOGUE, *extra)):
        keys = [k for k in (_norm(obj.name), _norm(obj.common)) if k]
        if want in keys:
            rank = 0
        elif any(k.startswith(want) for k in keys):
            rank = 1
        elif any(want in k for k in keys):
            rank = 2
        else:
            continue
        ranked.append((rank, i, obj))
    return [obj for _, _, obj in sorted(ranked, key=lambda r: r[:2])[:limit]]


def exact(text: str, extra: Sequence[SkyObject] = ()) -> SkyObject | None:
    """The object with this designation or common name. Case, spaces and signs are ignored, but numbers stay apart:
    "M 45" and "m-45" are M45, "M4 5" and "M4.5" are not."""
    def key(name: str) -> tuple:
        return _norm(name), re.findall(r"\d+", name)
    want = key(text)
    return next((o for o in (*PLANET_OBJECTS, *CATALOGUE, *extra) if want[0] and want in (key(o.name), key(o.common))), None)


def well_placed(site: Site, when: datetime, *, min_alt_deg: float = 30.0,
                max_alt_deg: float = 80.0, max_magnitude: float | None = None,
                kinds: tuple[str, ...] | None = None, limit: int = 30) -> list[Placed]:
    """Objects between the two altitudes and clear of the Sun, brightest first (unknown magnitude
    last). Above max_alt an alt-az mount tracks badly. Says nothing about daylight, the Moon or
    clouds. The Moon and planets come first."""
    sun = sun_position(site, when)
    fixed = list(CATALOGUE)
    ra, dec = [o.ra_deg for o in fixed], [o.dec_deg for o in fixed]
    az, alt = radecs_to_altaz(ra, dec, site, when)
    _, later = radecs_to_altaz(ra, dec, site, when + timedelta(minutes=1))
    found = [(o, float(a), float(h), bool(n > h)) for o, a, h, n in zip(fixed, az, alt, later)]
    for o in PLANET_OBJECTS:
        now = body_altaz(o.name, site, when)
        soon = body_altaz(o.name, site, when + timedelta(minutes=1))
        found.append((o, now.az_deg, now.alt_deg, soon.alt_deg > now.alt_deg))
    out = [Placed(o, a, h, up) for o, a, h, up in found
           if min_alt_deg <= h <= max_alt_deg
           and (kinds is None or o.kind in kinds)
           and (max_magnitude is None or o.ra_deg is None
                or (o.magnitude is not None and o.magnitude <= max_magnitude))
           and sun_safe(a, h, *sun, exclusion_deg=SUN_EXCLUSION_DEG)]
    out.sort(key=lambda p: (p.obj.ra_deg is not None,
                            99.0 if p.obj.magnitude is None else p.obj.magnitude, -p.alt_deg))
    return out[:limit]
