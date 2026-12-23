"""Solving, without ASTAP: a made-up sky and a stand-in for the ASTAP program."""
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from astropy.wcs import WCS

import synthetic_sky as sky
from astro_id.core import data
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
    assert not hasattr(_astro_id.engine, "solve_with_astrometry_net")     # the upload is not in astro-id's core
    for name in ("de421.bsp", "IAU-CSN.txt", "hipparcos.npz"):
        (catalogue / name).unlink()
    sky.forget()
    for load in (data.ephemeris, data.star_names, data.hipparcos):
        with pytest.raises(solving.MissingData):
            load()
    assert {f.name for f in solving.missing(solving.NAMING)} == {"de421.bsp", "IAU-CSN.txt", "hip_main.dat"}


# ---- the ASTAP call itself, with a small Python program in ASTAP's place
ANSWER = ("PLTSOLVD=T\nCRPIX1=500\nCRPIX2=500\nCRVAL1=84.0\nCRVAL2=3.0\nCD1_1=-0.03\nCD1_2=0\nCD2_1=0\nCD2_2=0.03\n")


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
                      "pathlib.Path(sys.argv[2]).with_suffix('.ini').write_text(" + repr(ANSWER) + ")")
    head = solver._run_astap(lambda: 20.0, (90.0, -30.0), [], tmp_path / "a.fits", 30.0, tmp_path / "x.exe", None,
                             None, 0.014)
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


def test_a_wrong_start_is_never_reported_as_a_position(catalogue, astap, monkeypatch):
    """ASTAP pointing anywhere else in the sky: astro-id still fits many stars, loosely (grade C)."""
    rng = np.random.default_rng(5)
    scale = np.degrees(36.0 / sky.W / sky.FOCAL)

    def elsewhere(gray, _scale, w, h, *_a, **_k):
        turn = rng.uniform(0, 2 * np.pi)
        wcs = WCS(naxis=2)
        wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
        wcs.wcs.crval = [rng.uniform(150, 330), rng.uniform(-60, 60)]      # the photo is at RA 84
        wcs.wcs.crpix = [w / 2, h / 2]
        wcs.wcs.cd = scale * np.array([[-np.cos(turn), np.sin(turn)], [np.sin(turn), np.cos(turn)]])
        return wcs
    monkeypatch.setattr(_astro_id.engine, "solve_with_astap", elsewhere)
    sky.use_catalogue(monkeypatch, catalogue, stars=30000)     # as dense as the real sky
    jpeg = sky.photo(crowd=5000)
    assert not any(Solver(limit_s=60, mode="fast").solve(jpeg, SHOT).ok for _ in range(2))
    monkeypatch.setattr(_astro_id.engine, "chance_match", lambda *a, **k: 0.0)     # astro-id's own check; ours must hold alone
    results = [Solver(limit_s=60, mode="fast").solve(jpeg, SHOT) for _ in range(5)]
    assert not any(r.ok for r in results)
    weak = [r for r in results if r.code == "weak"]
    assert weak, "astro-id accepted none of them: this test no longer covers the grade check"
    assert all(r.grade == "C" and r.residual_px > 2 and r.ra_deg is None and r.solution is None and "trust" in r.reason
               for r in weak)


@pytest.fixture
def real_call(astap, monkeypatch):
    """One attempt through the real ASTAP call and the reading of its answer."""
    def once(gray, scale, w, h, log, det=None, trail=None):
        engine = _astro_id.engine
        head = engine.run_astap(astap / "a.fits", 30.0, astap / "astap_cli.exe", None)
        return head and engine._wcs_from_header_dict(head, w, h)
    monkeypatch.setattr(_astro_id.engine, "solve_with_astap", once)


@pytest.mark.parametrize("answer", ["PLTSOLVD=T\n", ANSWER.replace("84.0", "8#.0"), ANSWER.replace("=3.0", "=nan"),
                                    ANSWER.replace("0.03", "0")])
def test_damaged_astap_answer(catalogue, real_call, monkeypatch, answer):
    fake_astap(monkeypatch, "import sys, pathlib\n"
               f"pathlib.Path(sys.argv[2]).with_suffix('.ini').write_text({answer!r})")
    r = Solver(mode="fast").solve(sky.photo(faintest=5), SHOT)
    assert r.code == "astap_failed" and "damaged" in r.reason and any("damaged" in line for line in r.log)


def test_astap_that_does_not_start_or_crashes(catalogue, real_call, monkeypatch):
    r = Solver(mode="fast").solve(sky.photo(faintest=5), SHOT)     # astap_cli.exe is an empty file here
    assert r.code == "astap_failed" and "could not be started" in r.reason
    if sys.platform == "win32":
        fake_astap(monkeypatch, "import ctypes; ctypes.windll.kernel32.ExitProcess(0xC0000005)")
        r = Solver(mode="fast").solve(sky.photo(faintest=5), SHOT)
        assert r.code == "astap_failed" and "0xc0000005" in r.reason


@pytest.mark.parametrize("damage", ["rubbish", "cut off", "original cut off"])
def test_damaged_catalogue(catalogue, astap, damage):
    jpeg = sky.photo(faintest=5)
    sky.forget()
    parsed = catalogue / "hipparcos.npz"
    whole = parsed.read_bytes()
    parsed.unlink()
    if damage == "original cut off":
        (catalogue / "hip_main.dat").write_text("half a file\n")
    else:
        parsed.write_bytes(b"rubbish" if damage == "rubbish" else whole[:5000])
    r = Solver().solve(jpeg, SHOT)
    assert r.code == "bad_catalogue" and "damaged" in r.reason


def test_an_unexpected_error_becomes_a_reason(catalogue, astap, monkeypatch, caplog):
    monkeypatch.setattr(_astro_id.engine, "solve_gray", lambda *a, **k: 1 / 0)
    r = Solver().solve(sky.photo(faintest=5), SHOT)
    assert r.code == "error" and "ZeroDivisionError" in r.log[0] and "ZeroDivisionError" in caplog.text
    assert not solver._patching.locked()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job object")
def test_astap_ends_when_the_program_is_killed(tmp_path):
    beat, child = tmp_path / "beat", tmp_path / "child.py"
    child.write_text("import sys, time\nfor i in range(300):\n    open(sys.argv[1], 'a').write('.')\n    time.sleep(0.1)\n")
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import subprocess, sys\nfrom pathlib import Path\nfrom astro_rig.solving import solver\n"
        "real = subprocess.Popen\n"
        f"cmd = {json.dumps([sys.executable, str(child), str(beat)])}\n"
        "solver.subprocess.Popen = lambda _cmd, **kw: real(cmd, **kw)\n"
        "solver._run_astap(lambda: 60.0, None, [], Path('a.fits'), 30.0, Path('x.exe'), None, None, None)\n")
    root = Path(__file__).parent.parent
    program = subprocess.Popen([sys.executable, "-c", f"import sys, runpy; sys.path.insert(0, {str(root)!r}); "
                                                      f"runpy.run_path({str(parent)!r})"])
    try:
        until = time.monotonic() + 60
        while not (beat.exists() and beat.stat().st_size > 3):
            assert time.monotonic() < until and program.poll() is None
            time.sleep(0.1)
    finally:
        program.kill()                 # as Task Manager does: no clean-up code runs
        program.wait()
    time.sleep(1.0)
    size = beat.stat().st_size
    time.sleep(1.5)
    assert beat.stat().st_size == size, "the helper is still running"
