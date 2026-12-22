"""Solving, without ASTAP: a made-up sky and a stand-in for the ASTAP program."""
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import synthetic_sky as sky
from astro_id import data
from astro_rig import solving
from astro_rig.solving import Solver, _astro_id, solver

SHOT = SimpleNamespace(focal_mm=sky.FOCAL)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("the network was used")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setenv("ASTROMETRY_API_KEY", "a-key-that-must-not-matter")


@pytest.fixture
def catalogue(monkeypatch, tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    sky.use_catalogue(monkeypatch, folder)
    yield folder
    sky.forget()


@pytest.fixture
def astap(monkeypatch, tmp_path):
    """ASTAP "installed" with the W08 list; its answer is a slightly wrong true position, as ASTAP's is."""
    exe = tmp_path / "astap_cli.exe"
    exe.touch()
    (tmp_path / "w08_0101.001").touch()
    monkeypatch.setattr(_astro_id.engine, "find_astap", lambda: (exe, tmp_path))

    def answer(gray, scale, w, h, log, det=None, trail=None):
        wcs = sky.true_wcs()
        wcs.wcs.crval = [sky.CENTRE[0] + 0.02, sky.CENTRE[1] - 0.02]
        return wcs
    monkeypatch.setattr(_astro_id.engine, "solve_with_astap", answer)
    return tmp_path


def test_position_rotation_and_width(catalogue, astap):
    r = Solver().solve(sky.photo(), SHOT)
    assert r.ok and r.reason == "" and r.code == "" and r.grade == "A"
    assert r.ra_deg == pytest.approx(sky.CENTRE[0], abs=0.01) and r.dec_deg == pytest.approx(sky.CENTRE[1], abs=0.01)
    assert r.rotation_deg == pytest.approx(sky.ROTATION, abs=0.05)
    assert r.width_deg == pytest.approx(73.7, abs=0.2)
    assert r.residual_px < 0.5 and r.solution.wcs is not None and len(r.solution.match_hip) == r.stars


def test_few_stars_cloud_and_unreadable(catalogue, astap, monkeypatch):
    monkeypatch.setattr(_astro_id.engine, "solve_with_astap", lambda *a, **k: None)
    assert Solver().solve(sky.photo(faintest=-5), SHOT).code == "too_few_stars"
    assert Solver().solve(sky.photo(faintest=3, sky=120.0), SHOT).code == "cloud"
    assert Solver().solve(sky.photo(), SHOT).code == "no_match"
    assert Solver().solve(sky.photo(), None).code == "no_focal"
    assert Solver().solve(sky.photo(), SimpleNamespace(focal_mm=200.0)).code == "no_star_list"
    assert Solver().solve(b"not a photo", SHOT).code == "bad_photo"
    assert Solver().solve(sky.photo()[:100_000], SHOT).code == "bad_photo"


def test_missing_programs_and_files_are_named(catalogue, astap, monkeypatch):
    (catalogue / "hipparcos.npz").unlink()
    r = Solver().solve(b"", SHOT)
    assert r.code == "no_catalogue" and "hip_main.dat" in r.reason
    (astap / "w08_0101.001").unlink()
    assert Solver().solve(b"", SHOT).code == "no_star_list"
    monkeypatch.setattr(_astro_id.engine, "find_astap", lambda: (None, None))
    assert Solver().solve(b"", SHOT).code == "no_astap"


def test_nothing_can_be_downloaded_or_uploaded(catalogue):
    with pytest.raises(RuntimeError, match="never uploads"):
        _astro_id.engine.solve_with_astrometry_net(None, 1, 1, "key", [])
    for name in ("de421.bsp", "IAU-CSN.txt", "hipparcos.npz"):
        (catalogue / name).unlink()
    sky.forget()
    for load in (data.ephemeris, data.star_names, data.hipparcos):
        with pytest.raises(solving.MissingData):
            load()
    assert {f.name for f in solving.missing(solving.NAMING)} == {"de421.bsp", "IAU-CSN.txt", "hip_main.dat"}


# ---- the ASTAP call itself, with a small Python program in ASTAP's place
def fake_astap(monkeypatch, body):
    real = subprocess.Popen
    seen = []

    def start(cmd, **kw):
        seen.append(cmd)
        p = real([sys.executable, "-c", body, *cmd[1:]], **kw)
        seen.append(p)
        return p
    monkeypatch.setattr(solver.subprocess, "Popen", start)
    return seen


def test_hint_reaches_astap_and_the_answer_is_read(monkeypatch, tmp_path):
    seen = fake_astap(monkeypatch, "import sys, pathlib\n"
                      "pathlib.Path(sys.argv[2]).with_suffix('.ini').write_text('PLTSOLVD=T\\nCRVAL1=84.0\\n')")
    head = solver._run_astap(lambda: 20.0, (90.0, -30.0), tmp_path / "a.fits", 30.0, tmp_path / "x.exe", None, None, 0.014)
    assert head["CRVAL1"] == "84.0"
    cmd = seen[0]
    assert cmd[cmd.index("-ra") + 1] == "6.00000" and cmd[cmd.index("-spd") + 1] == "60.0000"
    assert cmd[cmd.index("-r") + 1] == "180" and cmd[cmd.index("-t") + 1] == "0.014"


@pytest.mark.parametrize("how", ["cancelled", "timeout"])
def test_cancel_and_time_limit_end_astap(catalogue, astap, monkeypatch, how):
    seen = fake_astap(monkeypatch, "import time; time.sleep(60)")
    monkeypatch.setattr(_astro_id.engine, "solve_with_astap", lambda gray, *a, **k: _astro_id.engine.run_astap(
        astap / "a.fits", 30.0, astap / "astap_cli.exe", None))
    before = _astro_id.engine.run_astap
    cancel = threading.Event()
    if how == "cancelled":
        threading.Timer(6.0, cancel.set).start()
    t0 = time.monotonic()
    r = Solver(limit_s=6.0 if how == "timeout" else 50.0).solve(sky.photo(), SHOT, cancel=cancel)
    assert r.code == how and not r.ok and time.monotonic() - t0 < 20
    assert all(p.poll() is not None for p in seen[1::2])        # nothing left running
    assert _astro_id.engine.run_astap is before


def test_cancelled_before_it_starts(catalogue, astap):
    stop = threading.Event()
    stop.set()
    assert Solver().solve(sky.photo(), SHOT, cancel=stop).code == "cancelled"
