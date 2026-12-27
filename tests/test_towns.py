"""The town shown for the site."""
import pytest

from astro_rig.session import towns


@pytest.mark.parametrize("lat, lon, name", [
    (40.71, -74.01, "New York City, New York"), (52.52, 13.4, "Berlin, Germany"), (-33.87, 151.21, "Sydney, Australia"),
    (0.0, -140.0, ""),                                                 # open sea
])
def test_nearest_town(lat, lon, name):
    assert towns.near(lat, lon) == name


def test_the_date_line_is_no_wall(monkeypatch):
    monkeypatch.setattr(towns, "_towns", lambda: [(-16.8, 179.95, "West"), (-16.8, -179.0, "East")])
    assert towns.near(-16.8, -179.991) == "West"


def test_a_missing_list_costs_only_the_name(monkeypatch, tmp_path):
    monkeypatch.setattr(towns, "FILE", tmp_path / "none")
    towns._towns.cache_clear()
    towns.near.cache_clear()
    try:
        assert towns.near(52.52, 13.4) == ""
    finally:
        towns._towns.cache_clear()
        towns.near.cache_clear()
