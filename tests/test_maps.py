import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from appart_lyon.config import Place
from appart_lyon.maps import (
    MAPLIBRE_VERSION,
    WFS_URL,
    Network,
    TclNetworkSource,
    build_map_html,
    distance_m,
    lines_near,
    parse_network,
    stations_near,
)
from appart_lyon.models import GeoPoint

WORK = Place(name="Travail", address="Lyon", lat=45.7605, lon=4.8597)
CENTRE = Place(name="Bellecour", address="Lyon", lat=45.757597, lon=4.831662)
BRON = GeoPoint(lat=45.7355, lon=4.9112, radius_m=50, label="Bron")


def _line(
    code: str, family: str, colour: str, coords: list[list[float]], trace: str = "NOM"
) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "MultiLineString", "coordinates": [coords]},
        "properties": {
            "ligne": code,
            "famille_transport": family,
            "couleur_hex": colour,
            "type_trace": trace,
        },
    }


def _stop(name: str, desserte: str, lon: float, lat: float) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {"nom": name, "desserte": desserte},
    }


def _collection(*features: dict[str, Any]) -> dict[str, Any]:
    return {"type": "FeatureCollection", "features": list(features)}


METRO = _collection(
    _line("D", "MET", "#009E3D", [[4.83, 45.757], [4.87, 45.745], [4.88, 45.74]]),
    _line("F1", "FUN", "#992358", [[4.826, 45.760], [4.816, 45.757]]),
)
TRAM = _collection(
    _line("T5", "TRA", "#EC6608", [[4.88, 45.74], [4.905, 45.736], [4.915, 45.735]]),
    _line("T5", "TRA", "#EC6608", [[4.0, 45.0], [4.1, 45.1]], trace="TVX"),
)
STOPS = _collection(
    _stop("Bron Hôtel de Ville", "T5:A", 4.9110, 45.7357),
    _stop("Bron Hôtel de Ville", "T5:R", 4.9114, 45.7353),
    _stop("Grange Blanche", "D:A,T2:A", 4.879, 45.740),
    _stop("Bellecour", "A:A,D:R", 4.8317, 45.7576),
    _stop("Marché Bron", "39:A,79:R", 4.912, 45.736),
)


def _network() -> Network:
    return parse_network([METRO, TRAM], STOPS)


# --- Network ----------------------------------------------------------------------


def test_only_regular_traces_are_kept_with_their_colour() -> None:
    network = _network()

    assert sorted((line.code, line.colour) for line in network.lines) == [
        ("D", "#009E3D"),
        ("F1", "#992358"),
        ("T5", "#EC6608"),
    ]


def test_stations_are_metro_tram_stops_merged_by_name() -> None:
    stations = {station.name: station for station in _network().stations}

    assert set(stations) == {"Bron Hôtel de Ville", "Grange Blanche", "Bellecour"}
    bron = stations["Bron Hôtel de Ville"]
    assert bron.lines == ("T5",)
    assert bron.lat == pytest.approx(45.7355)
    assert stations["Grange Blanche"].lines == ("D", "T2")


def test_distance_is_about_right_in_lyon() -> None:
    # Bellecour to Part-Dieu: about 2.3 km.
    assert distance_m(45.7576, 4.8317, 45.7605, 4.8597) == pytest.approx(2200, rel=0.1)


def test_lines_near_the_listing_are_found() -> None:
    assert lines_near(_network(), BRON.lat, BRON.lon, radius_m=1000) == {"T5"}
    assert lines_near(_network(), BRON.lat, BRON.lon, radius_m=4000) == {"D", "T5"}


def test_closest_stations_come_first() -> None:
    names = [
        s.name for s in stations_near(_network(), BRON.lat, BRON.lon, 5000, limit=2)
    ]

    assert names == ["Bron Hôtel de Ville", "Grange Blanche"]


# --- HTML -------------------------------------------------------------------


def _map_data(html: str) -> dict[str, Any]:
    start = html.index("const DATA = ") + len("const DATA = ")
    end = html.index(";\n", start)
    return json.loads(html[start:end])


def test_html_pins_the_maplibre_version_and_the_free_tiles() -> None:
    html = build_map_html(BRON, WORK, CENTRE, _network())

    assert f"maplibre-gl@{MAPLIBRE_VERSION}/dist/maplibre-gl.js" in html
    assert "tiles.openfreemap.org" in html


def test_html_highlights_nearby_lines_and_labels_nearby_stations() -> None:
    data = _map_data(build_map_html(BRON, WORK, CENTRE, _network()))

    near = {
        f["properties"]["code"]: f["properties"]["near"]
        for f in data["lines"]["features"]
    }
    assert near == {"D": False, "F1": False, "T5": True}
    labels = [f["properties"]["label"] for f in data["stations"]["features"]]
    assert labels[0] == "Bron Hôtel de Ville (T5)"


def test_html_places_the_listing_and_both_reference_pins() -> None:
    data = _map_data(build_map_html(BRON, WORK, CENTRE, _network()))

    assert data["listing"] == {"lon": BRON.lon, "lat": BRON.lat, "radius_m": 50}
    assert [p["name"] for p in data["pins"]] == ["Travail", "Bellecour"]
    west, south, east, north = data["bounds"]
    assert west <= CENTRE.lon and east >= BRON.lon
    assert south <= BRON.lat and north >= CENTRE.lat


def test_station_names_cannot_break_out_of_the_script() -> None:
    stops = _collection(
        _stop("</script><script>alert(1)</script>", "T5:A", 4.911, 45.7356)
    )
    html = build_map_html(BRON, WORK, CENTRE, parse_network([TRAM], stops))

    assert "</script><script>alert" not in html


def test_without_network_data_the_map_still_has_the_listing() -> None:
    data = _map_data(build_map_html(BRON, WORK, CENTRE, None))

    assert data["lines"]["features"] == []
    assert data["listing"]["lat"] == BRON.lat


# --- Download and cache -----------------------------------------------------


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as mocked:
        yield mocked


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    with httpx.Client() as opened:
        yield opened


def _mock_wfs(router: respx.MockRouter) -> respx.Route:
    def answer(request: httpx.Request) -> httpx.Response:
        typename = request.url.params["typename"]
        if "lignemf" in typename:
            return httpx.Response(200, json=METRO)
        if "lignetram" in typename:
            return httpx.Response(200, json=TRAM)
        return httpx.Response(200, json=STOPS)

    return router.get(url__startswith=WFS_URL).mock(side_effect=answer)


def test_network_is_downloaded_once_then_read_from_the_cache(
    router: respx.MockRouter, client: httpx.Client, tmp_path: Path
) -> None:
    route = _mock_wfs(router)

    first = TclNetworkSource(client, tmp_path).load()
    second = TclNetworkSource(client, tmp_path).load()

    assert route.call_count == 3
    assert first is not None and second is not None
    assert {line.code for line in second.lines} == {"D", "F1", "T5"}


def test_stale_cache_is_refreshed(
    router: respx.MockRouter, client: httpx.Client, tmp_path: Path
) -> None:
    route = _mock_wfs(router)
    TclNetworkSource(client, tmp_path).load()
    old = time.time() - 40 * 24 * 3600
    for file in tmp_path.iterdir():
        os.utime(file, (old, old))

    TclNetworkSource(client, tmp_path).load()

    assert route.call_count == 6


def test_download_failure_keeps_the_old_cache(
    router: respx.MockRouter, client: httpx.Client, tmp_path: Path
) -> None:
    route = _mock_wfs(router)
    TclNetworkSource(client, tmp_path).load()
    old = time.time() - 40 * 24 * 3600
    for file in tmp_path.iterdir():
        os.utime(file, (old, old))
    route.mock(return_value=httpx.Response(503))

    network = TclNetworkSource(client, tmp_path).load()

    assert network is not None and network.lines


def test_no_cache_and_no_download_gives_none(
    router: respx.MockRouter, client: httpx.Client, tmp_path: Path
) -> None:
    router.get(url__startswith=WFS_URL).mock(side_effect=httpx.ConnectError("down"))

    assert TclNetworkSource(client, tmp_path).load() is None


def test_a_precise_listing_keeps_its_neighbourhood_in_view() -> None:
    data = _map_data(build_map_html(BRON, WORK, CENTRE, _network()))

    _, south, east, _ = data["bounds"]
    margin = 1_000  # metres of neighbourhood on every side, at least
    assert distance_m(BRON.lat, BRON.lon, BRON.lat, east) >= margin
    assert distance_m(BRON.lat, BRON.lon, south, BRON.lon) >= margin


def test_the_image_credits_the_map_data() -> None:
    html = build_map_html(BRON, WORK, CENTRE, _network())

    assert "© OpenStreetMap" in html
    assert "OpenFreeMap" in html
