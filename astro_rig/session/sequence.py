"""The photo sequence. It works through the few calls of `Rig`, never with a device."""
from __future__ import annotations

import time
from pathlib import Path

from .place import Clock
from .runs import Rig, _Run
from .stacking import MIN_USED, Photo, Stacking, without_picture
from .storage import PhotoStore, check_room, photo_folder, save_parts, save_photo
from .worker import Cancelled, PartOfShot, SessionError

IN_STATUS = 50            # photos in every status; the page asks for the whole list when it changed


def doubled(exposure_s: float | None, took_s: float, raw: bool) -> bool:
    """The camera took a dark photo as long as the photo itself (its long exposure noise reduction). Fetching the files
    takes some seconds too, a JPEG about 3 and a RAW more, so short exposures cannot tell."""
    return bool(exposure_s and exposure_s >= 6 and took_s - exposure_s > 0.5 * exposure_s + (6.5 if raw else 2.5))


class PhotoSequence(_Run):
    """N photos, or as many as fit in a time, with one exposure; each saved on this machine as it arrives and then handed to the stack."""

    def __init__(self, rig: Rig, photos: PhotoStore, folder: Path, clock: Clock, stacking: Stacking):
        super().__init__(rig, photos)
        self.noise_photo = False                 # the last photo took twice its exposure
        self.folder, self._clock, self._stacking = folder, clock, stacking
        self.shutter: str | None = None
        self.count = self.taken = 0              # count 0: until the time is over
        self._seconds, self._into = 0.0, ""
        self.items: list[Photo] = []
        self._stack = None
        self._saved_in: Path | None = None

    def check_room(self, count: int, raw: bool) -> None:
        check_room(self.folder, count, raw)

    def start(self, shutter: str | None, count: int, seconds: float = 0.0, into: str = "") -> None:
        """`into`: a folder inside the day's folder. With count 0 no photo begins after `seconds`."""
        self._seconds, self._into = seconds, into
        self.shutter, self.count, self.taken, self.items = shutter, count, 0, []
        self._saved_in, self.noise_photo = None, False
        self._stack = self._stacking.begin(count or MIN_USED)
        self._launch()

    def view(self) -> dict:
        return {"state": self.state, "message": self.message, "settings_error": self.settings_error,
                "noise_photo": self.noise_photo,
                "count": self.count, "taken": self.taken, "folder": str(self._saved_in or photo_folder(self.folder, self._into)),
                "photos": [p.view() for p in self.items[-IN_STATUS:]]}

    def listing(self) -> dict:
        """All photos. The revision is read first: a change meanwhile makes the page ask again."""
        return {"revision": self._stacking.revision, "photos": [p.view() for p in list(self.items)]}

    def _guard(self) -> None:
        stack = self._stack                      # a new sequence may start as soon as this one has ended
        try:
            super()._guard()
        finally:
            self._stacking.end(stack)

    def _work(self, original):
        if self.shutter:
            self._change(original, "shutter", self.shutter, must=True)
        n, until = 0, time.monotonic() + self._seconds
        while n < self.count or (not self.count and (n == 0 or time.monotonic() < until)):
            n += 1
            if self.cancel_event.is_set():
                raise Cancelled("Stopped.")
            self._take(n)
        return "done", ""

    def _take(self, n: int) -> None:
        """One photo. Nothing keeps the RAW after this: it is 61 to 123 MB."""
        which = f"Photo {n}{f' of {self.count}' if self.count else ''}"
        try:
            when = self._clock()
            # Not cut short by cancel: a photo already being taken is still saved.
            began = time.monotonic()
            shot = self.rig.shoot().result()
            self.noise_photo = doubled(shot.exposure_s, time.monotonic() - began, shot.raw is not None)
            path, raw, problem = save_photo(self.folder, shot.name, shot.jpeg, shot.raw, shot.raw_name, self._into)
        except PartOfShot as exc:
            raise SessionError(f"{which} failed: {exc} {save_parts(self.folder, exc.files, self._into)}") from None
        except (SessionError, OSError) as exc:
            raise SessionError(f"{which} failed: {exc}") from exc
        self._saved_in = path.parent
        photo = Photo(n, self.photos.add(shot.jpeg, again=path.read_bytes), path, when, without_picture(shot), raw)
        self.items = [*self.items, photo]
        self.taken = n
        self._stacking.add(self._stack, photo)
        self._stacking.changed()
        if problem:
            raise SessionError(f"The RAW of photo {n} could not be saved: {problem}. Its JPEG is saved.")
