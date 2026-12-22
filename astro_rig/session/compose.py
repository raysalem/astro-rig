"""The one place that chooses which parts a session runs with."""
from __future__ import annotations

from pathlib import Path

from .session import Parts, Session
from .worker import SessionError


def installed_parts(simulated: bool, data_dir: Path) -> Parts:
    """The parts of this build. Nothing is opened here: the openers run when the user presses Connect.

    Each part is imported when it is needed, so a missing driver becomes a message on the page and not
    a server that does not start. solving/ and pointing/ plug in as `solve` and `fit_model`.
    """
    def open_mount(on_stop_unconfirmed):
        try:
            if simulated:
                from astro_rig.sim.mount import SimMount as connect
            else:
                from astro_rig.mount import connect
        except ImportError as exc:
            raise SessionError(f"The mount part cannot be loaded: {exc}") from exc
        return connect(on_stop_unconfirmed=on_stop_unconfirmed)

    def open_camera():
        try:
            if simulated:
                from astro_rig.sim.camera import SimCamera as Camera
            else:
                from astro_rig.camera import SonyCamera as Camera
        except ImportError as exc:
            raise SessionError(f"The camera part cannot be loaded: {exc}") from exc
        return Camera()

    try:
        from astro_rig.camera import SetupStore
        setups = SetupStore(data_dir / "setups")
    except ImportError:
        setups = None
    return Parts(open_mount, open_camera, setups=setups, simulated=simulated)


def build_session(parts: Parts, data_dir: Path) -> Session:
    return Session(parts, data_dir)
