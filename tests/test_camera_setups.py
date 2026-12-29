import pytest

from astro_rig.camera import CameraError, SetupError, SetupStore
from camera_guard import no_hardware  # noqa: F401  (autouse)

ALIGN = {"shutter": "2", "iso": "1600", "fnumber": "2.8", "wb": "auto", "focus": "mf", "size": "S"}


def test_save_list_load_delete(tmp_path):
    store = SetupStore(tmp_path / "setups")
    assert store.list() == []
    store.save("Alignment", ALIGN)
    store.save("moon 2", {"shutter": "0.1", "iso": "AUTO"})
    assert store.list() == ["Alignment", "moon 2"]
    assert store.load("Alignment") == ALIGN
    assert store.load("moon 2") == {"iso": "auto", "shutter": "1/10"}
    assert 'shutter = "2"\n' in (tmp_path / "setups" / "Alignment.toml").read_text(encoding="utf-8")
    store.delete("moon 2")
    assert store.list() == ["Alignment"]
    for call in (store.load, store.delete):
        with pytest.raises(SetupError, match="no setup"):
            call("moon 2")


def test_never_overwrites_silently(tmp_path):
    store = SetupStore(tmp_path)
    store.save("a", ALIGN)
    with pytest.raises(SetupError, match="already exists"):
        store.save("a", {"iso": "100"})
    assert store.load("a") == ALIGN
    store.save("a", {"iso": "100"}, overwrite=True)
    assert store.load("a") == {"iso": "100"} and [p.name for p in tmp_path.iterdir()] == ["a.toml"]


@pytest.mark.parametrize("name", ["", "..", "../x", "a/b", "a\\b", "c:x", "a.toml", "x ", " x", "-x", "con", "AUX",
                                  "Nul", "com1", "LPT9", "é", "a\n", "a" * 65])
def test_bad_names(tmp_path, name):
    store = SetupStore(tmp_path / "s")
    for call in (lambda: store.save(name, ALIGN), lambda: store.load(name), lambda: store.delete(name)):
        with pytest.raises(SetupError, match="bad setup name"):
            call()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("text", ['iso = "7"', "zoom = 2", "iso = true", "iso = [1]", "not toml", "",
                                  '[x]\niso = "100"'])
def test_bad_files_are_refused_on_load(tmp_path, text):
    (tmp_path / "bad.toml").write_text(text, encoding="utf-8")
    with pytest.raises(CameraError, match="bad"):
        SetupStore(tmp_path).load("bad")


def test_hand_written_numbers_and_bad_values_on_save(tmp_path):
    (tmp_path / "hand.toml").write_text("iso = 800\nshutter = 2.0\n", encoding="utf-8")
    assert SetupStore(tmp_path).load("hand") == {"iso": "800", "shutter": "2"}
    with pytest.raises(SetupError, match="shutter"):
        SetupStore(tmp_path).save("x", {"shutter": "99"})
    assert not (tmp_path / "x.toml").exists()


def test_setups_from_before_raw_still_load_and_new_ones_keep_the_file_type(tmp_path):
    (tmp_path / "old.toml").write_text('focus = "mf"\niso = "1600"\nsize = "L"\n', encoding="utf-8")
    store = SetupStore(tmp_path)
    assert store.load("old") == {"focus": "mf", "iso": "1600", "size": "L"}
    store.save("new", {**ALIGN, "quality": "Extra Fine", "format": "RAW+JPEG"})
    assert store.load("new") == {**ALIGN, "quality": "extra fine", "format": "raw+jpeg"}
