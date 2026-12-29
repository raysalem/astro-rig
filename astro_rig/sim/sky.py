"""The sky over the simulated mount: real star positions, seen by a camera on a mount that is set up a little wrong.

This file knows no star list, site or clock: the session hands them in (this package may not import the solver's
catalogue or the pointing maths). `Misalignment` is written on its own on purpose, so that a test can compare the
fitted pointing model with it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

import numpy as np
from PIL import Image

SENSOR_MM = 36.0
SKY_LEVEL, NOISE = 12, 2.0         # grey levels of an empty sky


def _spin(axis, deg: float) -> np.ndarray:
    """Rotation about a unit axis."""
    x, y, z = axis
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    a = math.radians(deg)
    return np.eye(3) + math.sin(a) * k + (1 - math.cos(a)) * k @ k


@dataclass(frozen=True)
class Misalignment:
    """How the simulated mount really stands. The alignment has to find this out."""
    az_zero_deg: float = 37.3      # true azimuth when the mount says 0
    alt_zero_deg: float = 1.8      # true altitude when the mount says 0
    tilt_deg: float = 0.7          # the base is not level ...
    tilt_towards_deg: float = 110.0    # ... it leans this way

    def look(self, az_deg: float, alt_deg: float) -> np.ndarray:
        """Where the camera looks for these mount angles: a unit vector (north, east, up)."""
        a, h = math.radians(az_deg + self.az_zero_deg), math.radians(alt_deg + self.alt_zero_deg)
        t = math.radians(self.tilt_towards_deg)
        level = np.array([math.cos(h) * math.cos(a), math.cos(h) * math.sin(a), math.sin(h)])
        return _spin((-math.sin(t), math.cos(t), 0.0), self.tilt_deg) @ level

    def mount_to_sky(self, az_deg: float, alt_deg: float) -> tuple[float, float]:
        n, e, up = self.look(az_deg, alt_deg)
        return math.degrees(math.atan2(e, n)) % 360.0, math.degrees(math.asin(max(-1.0, min(1.0, up))))


class SimSky:
    """`angles()` gives the mount angles now. `horizon()` gives a 3x3 matrix now: its columns are the directions
    north, east and up as unit vectors in the star list's own frame."""

    def __init__(self, ra_deg, dec_deg, mag, horizon: Callable[[], np.ndarray],
                 angles: Callable[[], tuple[float, float]], truth: Callable[[], Misalignment] = Misalignment):
        ra, dec = np.radians(np.asarray(ra_deg, float)), np.radians(np.asarray(dec_deg, float))
        self._stars = np.stack([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)], axis=-1)
        self._mag = np.asarray(mag, float)
        self._horizon, self._angles, self.truth = horizon, angles, truth
        self._rng = np.random.default_rng(1)
        self._noise = np.rint(self._rng.normal(0, NOISE, (1024, 1024))).astype(np.int16)

    def draw(self, size: tuple[int, int], focal_mm: float, light: float, faintest: float) -> Image.Image:
        """`light`: 1 for 2 s at ISO 1600 and f/2.8. The top of the picture is up on the mount."""
        w, h = size
        az, alt = self._angles()
        truth = self.truth()
        u, _, vt = np.linalg.svd(self._horizon())
        frame = u @ vt             # aberration bends the axes by up to 20"; the picture needs exact right angles
        centre, above = frame @ truth.look(az, alt), frame @ truth.look(az, alt + 1.0)
        top = above - (above @ centre) * centre
        top /= np.linalg.norm(top)
        right = np.cross(centre, top)
        f = w * focal_mm / SENSOR_MM

        seen = (self._stars @ centre > 0.3) & (self._stars @ frame[:, 2] > 0) & (self._mag <= faintest)
        s, mag = self._stars[seen], self._mag[seen]
        depth = s @ centre
        x, y = w / 2 + f * (s @ right) / depth, h / 2 - f * (s @ top) / depth
        inside = (x > -20) & (x < w + 20) & (y > -20) & (y < h + 20)

        a, b = self._rng.integers(0, 1024, 2)
        noise = np.roll(self._noise, (a, b), (0, 1))
        img = np.tile(noise, (h // 1024 + 1, w // 1024 + 1))[:h, :w] + np.int16(SKY_LEVEL * min(6.0, light) ** 0.5)
        for px, py, m in zip(x[inside], y[inside], mag[inside]):
            sigma = 1.2 + 0.35 * max(0.0, 4.0 - m)
            peak = min(900.0, 255.0 * light * 10 ** (-0.4 * (m - 4.5) * 0.7))
            if peak < 1:
                continue
            r = int(4 * sigma) + 1
            x0, x1 = max(0, int(px) - r), min(w, int(px) + r + 1)
            y0, y1 = max(0, int(py) - r), min(h, int(py) + r + 1)
            if x0 >= x1 or y0 >= y1:
                continue
            gx = np.exp(-(np.arange(x0, x1) - px) ** 2 / (2 * sigma ** 2))
            gy = np.exp(-(np.arange(y0, y1) - py) ** 2 / (2 * sigma ** 2))
            img[y0:y1, x0:x1] += (peak * gy[:, None] * gx).astype(np.int16)
        return Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))
