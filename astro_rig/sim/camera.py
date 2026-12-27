"""A camera that draws its own star field: same interface as camera.SonyCamera, no hardware.

With a `sky` (sky.SimSky) it shows the real stars over the simulated mount, which can be plate-solved. Without one
the stars are random and cannot. It offers no RAW: there is no way to write a real one, and a made-up file would be
refused by the stack.
"""
from __future__ import annotations

import io
import random
import time
from datetime import datetime
from fractions import Fraction
from typing import Callable, Iterable, Mapping

from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import IFDRational

from astro_rig.camera import CameraError, Shot, read_shot
from astro_rig.camera import values
from astro_rig.camera.shot import EXIF_IFD

SIZES = {"L": (9504, 6336), "M": (6240, 4160), "S": (4752, 3168)}
LIVE_SIZE = (1024, 680)
FOCAL_MM = 20
FAINTEST, LIVE_FAINTEST = 7.5, 5.5          # magnitudes drawn from the star list
LIVE_FRAME_S = 1 / 23
DOWNLOAD_S = {"L": 0.6, "M": 0.4, "S": 0.2}
CHOICES = {
    "focus": ["mf", "af-s", "af-c", "af-a"],
    "iso": ["auto", "100", "200", "400", "800", "1600", "3200", "6400", "12800"],
    "shutter": ["1/1000", "1/250", "1/60", "1/15", "1/4", "0.5", "1", "2", "4", "8", "15", "30"],
    "fnumber": ["1.8", "2", "2.8", "4", "5.6", "8"],
    "wb": ["auto", "daylight", "tungsten"],
    "size": ["L", "M", "S"],
    "format": ["jpeg"],
    "quality": ["extra fine", "fine", "standard"],
}
JPEG_QUALITY = {"extra fine": 95, "fine": 90, "standard": 80}


class SimCamera:
    """`fail` names methods that raise CameraError; it can be changed at any time.

    `sleep` stands in for the camera's delays; `scale` divides the photo size (L, M, S
    keep their ratios) to make tests fast.
    """

    def __init__(self, fail: Iterable[str] = (), sleep: Callable[[float], None] = time.sleep,
                 scale: int = 1, seed: int = 1, sky=None, clock: Callable[[], datetime] = datetime.now):
        self.fail = set(fail)
        self._sleep, self._scale, self._sky, self._clock = sleep, scale, sky, clock
        rnd = random.Random(seed)
        self._stars = [(rnd.random(), rnd.random(), rnd.random() ** 4) for _ in range(500)]
        self._noise = random.Random(seed + 1)
        self._settings = {"focus": "mf", "iso": "1600", "shutter": "2", "fnumber": "2.8", "wb": "auto", "size": "L",
                          "format": "jpeg", "quality": "fine"}
        self._shots = 0
        self._closed = False

    def _check(self, what: str) -> None:
        if self._closed:
            raise CameraError("the camera is closed")
        if what in self.fail:
            raise CameraError(f"simulated failure in {what}")

    def status(self) -> Mapping[str, object]:
        self._check("status")
        return {"model": "Simulated camera", "mode": "M", "battery_pct": 100,
                "focus": self._settings["focus"], "busy": False}

    def settings(self) -> Mapping[str, str]:
        self._check("settings")
        return dict(self._settings)

    def choices(self) -> Mapping[str, list[str]]:
        self._check("choices")
        return {name: list(texts) for name, texts in CHOICES.items()}

    def apply(self, changes: Mapping[str, str]) -> Mapping[str, str]:
        self._check("apply")
        wanted = {}
        for name, text in changes.items():
            try:
                wanted[name] = values.normalise(name, text)
            except ValueError as e:
                raise CameraError(str(e)) from None
            if wanted[name] not in CHOICES[name]:
                raise CameraError(f"{name}: the camera does not offer {text!r}")
        self._settings.update(wanted)
        return dict(self._settings)

    def _exposure(self) -> tuple[float, int, float]:
        s = self._settings
        seconds = values.exposure_seconds(values.shutter_code(s["shutter"]))
        iso = 1600 if s["iso"] == "auto" else int(s["iso"])
        return seconds, iso, float(s["fnumber"])

    def _picture(self, size: tuple[int, int], faintest: float) -> Image.Image:
        if self._sky is None:
            return self._draw(size)
        seconds, iso, fnumber = self._exposure()
        return self._sky.draw(size, FOCAL_MM, seconds * iso / fnumber ** 2 / (2 * 1600 / 2.8 ** 2), faintest)

    def _draw(self, size: tuple[int, int]) -> Image.Image:
        """Stars brighten with exposure, ISO and aperture; each call they drift and twinkle a little."""
        seconds, iso, fnumber = self._exposure()
        light = seconds * iso / fnumber ** 2 / (2 * 1600 / 2.8 ** 2)     # 1 at 2 s, ISO 1600, f/2.8
        w, h = size
        img = Image.new("L", size, min(120, round(12 * light)))
        draw = ImageDraw.Draw(img)
        dx, dy = (self._noise.uniform(-0.5, 0.5) * w / LIVE_SIZE[0] for _ in range(2))
        for x, y, mag in self._stars:
            level = (60 + 195 * mag) * light ** 0.5 * self._noise.uniform(0.9, 1.1)
            r = max(1.0, w / LIVE_SIZE[0] * (0.7 + 2.0 * mag))
            cx, cy = x * w + dx, y * h + dy
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=min(255, round(level)))
        return img

    def live_frame(self) -> bytes | None:
        self._check("live_frame")
        self._sleep(LIVE_FRAME_S)
        out = io.BytesIO()
        self._picture(LIVE_SIZE, LIVE_FAINTEST).save(out, "JPEG", quality=80)
        return out.getvalue()

    def shoot(self) -> Shot:
        self._check("shoot")
        seconds, iso, fnumber = self._exposure()
        size = self._settings["size"]
        when = self._clock()
        img = self._picture(tuple(n // self._scale for n in SIZES[size]), FAINTEST)   # the sky as the shutter opens
        self._sleep(0.3 + seconds + 1.5 + DOWNLOAD_S[size])   # trigger, exposure, ready, download
        exif = Image.Exif()
        exif[0x010F], exif[0x0110] = "astro-rig", "Simulated camera"
        tags = exif.get_ifd(EXIF_IFD)
        ratio = Fraction(seconds).limit_denominator(10000)
        tags[0x829A] = IFDRational(ratio.numerator, ratio.denominator)
        tags[0x829D] = IFDRational(round(fnumber * 100), 100)
        tags[0x8827] = iso
        tags[0x920A] = IFDRational(FOCAL_MM, 1)
        tags[0xA434] = "Simulated 20mm F1.8"
        tags[0x9003] = when.strftime("%Y:%m:%d %H:%M:%S")
        out = io.BytesIO()
        img.save(out, "JPEG", quality=JPEG_QUALITY[self._settings["quality"]], exif=exif)
        self._shots += 1
        return read_shot(out.getvalue(), f"SIM{self._shots:05d}.JPG")

    def close(self) -> None:
        self._closed = True
