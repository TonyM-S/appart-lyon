from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import respx

from appart_lyon.enrich.geocode import BAN_SEARCH_URL, Geocoder
from appart_lyon.models import LocationHint, LocationPrecision


def _feature(
    *,
    kind: str,
    label: str = "12 Rue Paul Bert 69003 Lyon",
    postcode: str = "69003",
    score: float = 0.9,
    lon: float = 4.85,
    lat: float = 45.76,
) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {
            "label": label,
            "score": score,
            "type": kind,
            "postcode": postcode,
        },
    }


def _response(*features: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200, json={"type": "FeatureCollection", "features": list(features)}
    )


@pytest.fixture
def ban() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        yield router


@pytest.fixture
def geocoder() -> Iterator[Geocoder]:
    with httpx.Client() as client:
        yield Geocoder(client)


def _hint(text: str, precision: LocationPrecision) -> LocationHint:
    return LocationHint(text=text, precision=precision)


@pytest.mark.parametrize(
    ("precision", "kind", "radius"),
    [
        (LocationPrecision.ADDRESS, "housenumber", 50),
        (LocationPrecision.STREET, "street", 300),
        (LocationPrecision.NEIGHBOURHOOD, "street", 800),
        (LocationPrecision.ADDRESS, "municipality", 2000),
    ],
)
def test_hint_radius_is_the_coarser_of_text_and_result(
    ban: respx.MockRouter,
    geocoder: Geocoder,
    precision: LocationPrecision,
    kind: str,
    radius: int,
) -> None:
    ban.get(BAN_SEARCH_URL).mock(return_value=_response(_feature(kind=kind)))

    point = geocoder.locate(_hint("12 rue Paul Bert", precision), "Lyon 3e")

    assert point is not None
    assert point.radius_m == radius
    assert (point.lat, point.lon) == (45.76, 4.85)
    assert point.label == "12 Rue Paul Bert 69003 Lyon"


def test_city_is_appended_to_the_query(
    ban: respx.MockRouter, geocoder: Geocoder
) -> None:
    route = ban.get(BAN_SEARCH_URL).mock(
        return_value=_response(_feature(kind="housenumber"))
    )

    geocoder.locate(_hint("12 rue Paul Bert", LocationPrecision.ADDRESS), "Lyon")

    assert route.calls.last.request.url.params["q"] == "12 rue Paul Bert, Lyon"


def test_street_named_after_a_town_still_gets_the_city(
    ban: respx.MockRouter, geocoder: Geocoder
) -> None:
    route = ban.get(BAN_SEARCH_URL).mock(
        return_value=_response(_feature(kind="street"))
    )

    geocoder.locate(_hint("Rue de Bron", LocationPrecision.STREET), "Bron")

    assert route.calls.last.request.url.params["q"] == "Rue de Bron, Bron"


def test_hint_query_without_city(ban: respx.MockRouter, geocoder: Geocoder) -> None:
    route = ban.get(BAN_SEARCH_URL).mock(
        return_value=_response(_feature(kind="street"))
    )

    geocoder.locate(_hint("Cours Lafayette", LocationPrecision.STREET), None)

    assert route.calls.last.request.url.params["q"] == "Cours Lafayette"


def test_no_hint_uses_the_city_centre(
    ban: respx.MockRouter, geocoder: Geocoder
) -> None:
    route = ban.get(BAN_SEARCH_URL).mock(
        return_value=_response(
            _feature(kind="municipality", label="Bron", postcode="69500")
        )
    )

    point = geocoder.locate(None, "Bron")

    assert point is not None
    assert point.radius_m == 2000
    assert route.calls.last.request.url.params["type"] == "municipality"


def test_unknown_hint_falls_back_to_city(
    ban: respx.MockRouter, geocoder: Geocoder
) -> None:
    ban.get(BAN_SEARCH_URL).mock(
        side_effect=[
            _response(),
            _response(_feature(kind="municipality", label="Bron", postcode="69500")),
        ]
    )

    point = geocoder.locate(_hint("Rue Inconnue", LocationPrecision.STREET), "Bron")

    assert point is not None
    assert point.label == "Bron"
    assert point.radius_m == 2000


@pytest.mark.parametrize(
    "feature",
    [
        pytest.param(_feature(kind="street", postcode="38200"), id="outside Rhône"),
        pytest.param(_feature(kind="street", score=0.2), id="low score"),
    ],
)
def test_untrustworthy_results_are_skipped(
    ban: respx.MockRouter, geocoder: Geocoder, feature: dict[str, Any]
) -> None:
    ban.get(BAN_SEARCH_URL).mock(return_value=_response(feature))

    assert geocoder.locate(_hint("Rue X", LocationPrecision.STREET), None) is None


def test_first_trustworthy_result_wins(
    ban: respx.MockRouter, geocoder: Geocoder
) -> None:
    ban.get(BAN_SEARCH_URL).mock(
        return_value=_response(
            _feature(kind="street", postcode="38200", label="Vienne"),
            _feature(kind="street", label="Rue de Lyon"),
        )
    )

    point = geocoder.locate(_hint("Rue X", LocationPrecision.STREET), None)

    assert point is not None
    assert point.label == "Rue de Lyon"


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(httpx.Response(500), id="server error"),
        pytest.param(httpx.ConnectTimeout("timeout"), id="timeout"),
        pytest.param(httpx.Response(200, text="not json"), id="invalid JSON"),
        pytest.param(httpx.Response(200, json={"oops": True}), id="unexpected shape"),
    ],
)
def test_service_failures_give_none(
    ban: respx.MockRouter,
    geocoder: Geocoder,
    failure: httpx.Response | Exception,
) -> None:
    route = ban.get(BAN_SEARCH_URL)
    if isinstance(failure, Exception):
        route.mock(side_effect=failure)
    else:
        route.mock(return_value=failure)

    assert geocoder.locate(_hint("Rue X", LocationPrecision.STREET), "Bron") is None


def test_nothing_to_locate_makes_no_request(
    ban: respx.MockRouter, geocoder: Geocoder
) -> None:
    route = ban.get(BAN_SEARCH_URL)

    assert geocoder.locate(None, None) is None
    assert not route.called
