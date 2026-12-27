"""Pasted target lists and the user's own objects."""
import pytest

from astro_rig import pointing
from astro_rig.session.compose import SIM_SITE, SIM_START
from astro_rig.session.place import Place
from astro_rig.session.sky import Sky
from astro_rig.session.targets import OwnObjects, declination, parse_list, right_ascension
from astro_rig.session.worker import SessionError


def find(text):
    found = pointing.exact(text)
    return found and found.name


@pytest.mark.parametrize("text, want", [
    ("M45 60\nVega 3 min\n\nM31 1.5 h", [("M45", 60), ("Vega", 3), ("M31", 90)]),
    ("Vega for 10mins, sirius for 3 min, orion nebula for 1hours", [("Vega", 10), ("Sirius", 3), ("M42", 60)]),
    ("M45: 60", [("M45", 60)]),
    ("M45, 60, M31", [("M45", 60), ("M31", 7)]),
    ("clusters: M41 M47 M49\n M50 M44\nstars: Polaris, \"Capella\"", [(n, 7) for n in ("M41", "M47", "M49", "M50", "M44", "Polaris", "Capella")]),
    ("Galaxies: M31 (Andromeda, 60), M64 (Black Eye)", [("M31", 7), ("M64", 7)]),
    ("M 45", [("M45", 7)]),
    ("M4 5", [("M4", 5)]),                       # not M45
    ("M-45 5, m 45", [("M45", 5), ("M45", 7)]),
    ("M45, M31, 60", [("M45", 7), ("M31", 60)]),
    ("NGC 7293 30; ngc7293", [("NGC7293", 30), ("NGC7293", 7)]),
])
def test_lists_as_people_write_them(text, want):
    assert parse_list(text, find, 7) == want


@pytest.mark.parametrize("text, why", [
    ("M45 60, M999, foo", "Not found: M999, foo. Nothing was added."), ("NGC 72 93", "Not found: NGC 72 93"),
    ("60", "Not found: 60"), ("M45 60, 30", "Not found: 30"), (" \n,", "empty"), ("M45 -5", "Not found"),
    ("Vega\nM31 at 21:15", "Not found: M31 at 21:15"), ("Vega\nM45, M31 1:30", "Not found: M31 1:30"), ("M45\nM31 1:30", "Not found: M31 1:30"),
    ("M45 60, M31 30, stars: Vega", "Not found: stars: Vega"), ("Vega\n60", "Not found: 60"), ("Vega\nVgea: 60", "Not found: 60"),
    ("M41 M47, 60", "Not found: 60"), ("M1-10", "Not found: M1-10"), ("M1.10", "Not found"), ("M4-5", "Not found"), ("M4.5", "Not found"),
    ("M1 2 3", "Not found: M1 2 3"), ("NGC 24 40", "Not found"), ("M45 (60 min)", "without brackets"), ("M45 (1h)", "without brackets"),
])
def test_a_list_that_is_not_understood_adds_nothing(text, why):
    with pytest.raises(SessionError, match=why):
        parse_list(text, find, 7)


@pytest.mark.parametrize("text, want", [("170.6358", 170.6358), ("11:22:32.6", 170.635833), ("11h 22m 32.6s", 170.635833),
                                        ("11h 22\u2032 32.6\u2033", 170.635833), ("11 22", 170.5), ("11h", 165), ("0", 0),
                                        ("11.5h", 172.5), ("170.5\u00b0", 170.5), ("11h22m", 170.5), ("11h 22 30", 170.625)])
def test_right_ascension(text, want):
    assert right_ascension(text) == pytest.approx(want, abs=1e-5)


@pytest.mark.parametrize("text, want", [("-87.3757", -87.3757), ("-87:22:32.6", -87.375722), ("+61\u00b0 11\u2032 15\u2033", 61.1875),
                                        ("-0:30", -0.5), ("\u22125d 30m", -5.5), ("- 5 30", -5.5), ("90", 90)])
def test_declination(text, want):
    assert declination(text) == pytest.approx(want, abs=1e-5)


@pytest.mark.parametrize("text", ["", "24h", "360", "-3", "11:75", "11.5:20", "1:2:3:4", "abc", "nan", "11h 22m x", "11h 32s", "20\u00b0 30'", "20 30'",
                                  "12d 30", "5m", "12s", "11h 2232", "11m 22h"])
def test_no_right_ascension(text):
    with pytest.raises(ValueError, match="no right ascension"):
        right_ascension(text)


@pytest.mark.parametrize("text", ["", "91", "90:00:01", "-95", "12:60", "--5", "5-6", "12d 30s", "12h 30m", "5'", "12\u00b0 3030"])
def test_no_declination(text):
    with pytest.raises(ValueError, match="no declination"):
        declination(text)


def test_own_objects_are_found_aimed_at_and_kept(tmp_path):
    file = tmp_path / "objects.txt"
    sky = Sky(Place(site=SIM_SITE, clock=lambda: SIM_START), OwnObjects(file))
    text = "# tonight\nC/2025 A1 (x), 1, 2"
    with pytest.raises(SessionError, match="Line 2: the name"):
        sky.set_own(text)
    text = "# tonight\nC/2025 A1, 11h 22m 32.6s, +13\u00b0 11\u2032 15\u2033\n\nMy star,170.5,-5"
    assert sky.set_own(text) == 2 and sky.own() == text
    assert sky.named("c/2025 a1") == "C/2025 A1" == sky.listing("2025", None)[0]["name"]
    assert sky._find("C/2025 A1").position(None, None) == pytest.approx((170.635833, 13.1875), abs=1e-5)
    assert parse_list("C/2025 A1 20, my star", sky.named, 7) == [("C/2025 A1", 20), ("My star", 7)]
    again = Sky(Place(site=SIM_SITE, clock=lambda: SIM_START), OwnObjects(file))
    assert again.own() == text and again.named("my star") == "My star"
    assert again.set_own("") == 0 and again.named("my star") is None


@pytest.mark.parametrize("text, why", [
    ("M45, 1, 2", "Line 1: there is already"), ("Pleiades, 1, 2", "already"), ("a, 1, 2\nA, 3, 4", "Line 2: there is already"),
    ("a, 1", "Line 1: write"), ("a b", "Line 1: write"), ("12, 1, 2", "needs a letter"), ("a, 25h, 2", "Line 1: .*no right"),
    ("a, 1, 95", "Line 1: .*no declination"), ("x: y, 1, 2", "none of"), ("M45 60, 1, 2", "reads as M45 with a time"),
    ("M31 2 h, 1, 2", "with a time"), ("comet 5, 1, 2\nComet, 3, 4", "with a time"), ("\n".join(f"a{i}, 1, 2" for i in range(201)), "At most 200"),
])
def test_objects_that_do_not_read_change_nothing(tmp_path, text, why):
    sky = Sky(Place(site=SIM_SITE, clock=lambda: SIM_START), OwnObjects(tmp_path / "objects.txt"))
    sky.set_own("Good, 1, 2")
    with pytest.raises(SessionError, match=why):
        sky.set_own(text)
    assert sky.own() == "Good, 1, 2" == (tmp_path / "objects.txt").read_text() and sky.named("good")


def test_a_file_that_does_not_read_can_be_corrected(tmp_path):
    (tmp_path / "objects.txt").write_text("Good, 1, 2\nBad, 1")
    own = OwnObjects(tmp_path / "objects.txt")
    assert own.known == () and own.text == "Good, 1, 2\nBad, 1"


def test_a_file_from_another_editor_is_read(tmp_path):
    (tmp_path / "objects.txt").write_bytes(b"\xef\xbb\xbf# mine\nGood, 1, 2")
    assert [o.name for o in OwnObjects(tmp_path / "objects.txt").known] == ["Good"]
    (tmp_path / "objects.txt").write_bytes(b"Good, 1, 2\nCaf\xe9, 3, 4")          # not UTF-8: nothing may get lost
    assert OwnObjects(tmp_path / "objects.txt").text.startswith("Good, 1, 2\nCaf")
