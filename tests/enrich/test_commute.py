from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx

from appart_lyon.config import CommuteSettings, Place, Places
from appart_lyon.enrich.commute import (
    CommuteService,
    grid_cell,
    next_departure,
)
from appart_lyon.models import GeoPoint
from appart_lyon.store import Store

PARIS = ZoneInfo("Europe/Paris")
TUESDAY, SATURDAY = 1, 5
PLACES = Places(
    work=Place(name="Travail", address="Lyon", lat=45.7605, lon=4.8597),
    centre=Place(name="Bellecour", address="Lyon", lat=45.757597, lon=4.831662),
)
HOME = GeoPoint(lat=45.7485, lon=4.8467, radius_m=50, label="Rue Paul Bert")
# Monday 2026-11-30 21:00 in Paris.
NOW = datetime(2026, 11, 30, 21, 0, tzinfo=PARIS)


# --- Departure dates ---------------------------------------------------------


def test_departure_is_the_coming_tuesday_at_the_given_time() -> None:
    departure = next_departure(NOW, TUESDAY, 8, 0)

    assert departure == datetime(2026, 12, 1, 8, 0, tzinfo=PARIS)


def test_departure_already_passed_today_moves_to_next_week() -> None:
    tuesday_9am = datetime(2026, 12, 1, 9, 0, tzinfo=PARIS)

    assert next_departure(tuesday_9am, TUESDAY, 8, 0) == datetime(
        2026, 12, 8, 8, 0, tzinfo=PARIS
    )


def test_departure_later_today_stays_today() -> None:
    tuesday_9am = datetime(2026, 12, 1, 9, 0, tzinfo=PARIS)

    assert next_departure(tuesday_9am, TUESDAY, 17, 30) == datetime(
        2026, 12, 1, 17, 30, tzinfo=PARIS
    )


@pytest.mark.parametrize("hours_later", range(0, 24 * 7, 5))
@pytest.mark.parametrize(
    ("weekday", "hour", "minute"), [(TUESDAY, 8, 0), (SATURDAY, 20, 0)]
)
def test_departure_is_always_future_on_the_right_weekday_and_paris_time(
    hours_later: int, weekday: int, hour: int, minute: int
) -> None:
    now = NOW + timedelta(hours=hours_later)

    departure = next_departure(now, weekday, hour, minute)
    local = departure.astimezone(PARIS)

    assert departure > now
    assert departure - now <= timedelta(days=7)
    assert (local.weekday(), local.hour, local.minute) == (weekday, hour, minute)


def test_departure_across_daylight_saving_change_keeps_local_time() -> None:
    before_spring_change = datetime(2027, 3, 26, 12, 0, tzinfo=PARIS)

    departure = next_departure(before_spring_change, TUESDAY, 8, 0)

    assert departure.astimezone(UTC).hour == 6  # 08:00 CEST


# --- Grid -------------------------------------------------------------------------


def test_points_about_50_m_apart_share_a_cell() -> None:
    assert grid_cell(45.7485, 4.8467) == grid_cell(45.7488, 4.8470)


def test_points_about_1_km_apart_do_not_share_a_cell() -> None:
    assert grid_cell(45.7485, 4.8467) != grid_cell(45.7575, 4.8467)


# --- OSRM (car) and Transitous (transit) -------------------------------------

OSRM = "https://router.project-osrm.org"
PLAN = "https://api.transitous.org/api/v1/plan"
TO_WORK = f"{OSRM}/route/v1/driving/{HOME.lon},{HOME.lat};4.8597,45.7605"
FROM_WORK = f"{OSRM}/route/v1/driving/4.8597,45.7605;{HOME.lon},{HOME.lat}"
SETTINGS = CommuteSettings()
# Departures for NOW: Tuesday 08:00 and Saturday 20:00, Paris time.
TUESDAY_8 = "2026-12-01T07:00:00Z"
SATURDAY_20 = "2026-12-05T19:00:00Z"


def _osrm(seconds: float) -> httpx.Response:
    return httpx.Response(200, json={"code": "Ok", "routes": [{"duration": seconds}]})


def _plan(
    departure: str, *arrivals_min: int, direct_min: int | None = None
) -> httpx.Response:
    start = datetime.fromisoformat(departure)
    itineraries = [
        {
            "startTime": (start + timedelta(minutes=2)).isoformat(),
            "endTime": (start + timedelta(minutes=minutes)).isoformat(),
            "duration": (minutes - 2) * 60,
        }
        for minutes in arrivals_min
    ]
    direct = [] if direct_min is None else [{"duration": direct_min * 60}]
    return httpx.Response(200, json={"itineraries": itineraries, "direct": direct})


def _plan_calls(router: respx.MockRouter) -> list[httpx.Request]:
    return [c.request for c in router.calls if str(c.request.url).startswith(PLAN)]


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as mocked:
        yield mocked


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "listings.db") as opened:
        yield opened


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    with httpx.Client() as opened:
        yield opened


def _service(
    client: httpx.Client,
    store: Store,
    settings: CommuteSettings = SETTINGS,
    now: Callable[[], datetime] = lambda: NOW,
) -> CommuteService:
    return CommuteService(client, PLACES, store, settings, now=now)


def _mock_all(router: respx.MockRouter) -> None:
    router.get(url__startswith=TO_WORK).mock(return_value=_osrm(600))
    router.get(url__startswith=FROM_WORK).mock(return_value=_osrm(660))
    router.get(url__startswith=PLAN).mock(
        side_effect=[_plan(TUESDAY_8, 45, 38), _plan(SATURDAY_20, 24)]
    )


def test_car_times_come_from_osrm_with_the_traffic_factors(
    router: respx.MockRouter, client: httpx.Client, store: Store
) -> None:
    _mock_all(router)

    commute = _service(client, store).compute(HOME)

    assert commute.car_to_work_offpeak_min == round(10 * SETTINGS.offpeak_factor, 1)
    assert commute.car_to_work_peak_min == round(10 * SETTINGS.peak_factor, 1)
    assert commute.car_from_work_peak_min == round(11 * SETTINGS.peak_factor, 1)


def test_transit_time_is_the_earliest_arrival_counted_from_the_departure(
    router: respx.MockRouter, client: httpx.Client, store: Store
) -> None:
    _mock_all(router)

    commute = _service(client, store).compute(HOME)

    assert commute.transit_to_work_min == 38  # waiting before boarding included
    assert commute.transit_to_centre_min == 24


def test_transitous_requests_use_coordinates_and_paris_departures(
    router: respx.MockRouter, client: httpx.Client, store: Store
) -> None:
    _mock_all(router)

    _service(client, store).compute(HOME)

    params = [dict(request.url.params) for request in _plan_calls(router)]
    assert params[0]["fromPlace"] == f"{HOME.lat},{HOME.lon}"
    assert params[0]["toPlace"] == "45.7605,4.8597"
    assert params[0]["time"] == TUESDAY_8
    assert params[0]["arriveBy"] == "false"
    assert params[1]["toPlace"] == "45.757597,4.831662"
    assert params[1]["time"] == SATURDAY_20


def test_walking_wins_when_it_is_faster(
    router: respx.MockRouter, client: httpx.Client, store: Store
) -> None:
    router.get(url__startswith=OSRM).mock(return_value=_osrm(600))
    router.get(url__startswith=PLAN).mock(
        return_value=_plan(SATURDAY_20, 30, direct_min=12)
    )

    commute = _service(client, store).compute(HOME)

    assert commute.transit_to_centre_min == 12


def test_transit_can_be_switched_off(
    router: respx.MockRouter, client: httpx.Client, store: Store
) -> None:
    _mock_all(router)

    commute = _service(
        client, store, settings=CommuteSettings(transit_enabled=False)
    ).compute(HOME)

    assert commute.car_to_work_peak_min is not None
    assert commute.transit_to_work_min is None
    assert _plan_calls(router) == []


def test_cache_hit_in_the_same_cell_makes_no_http_call(
    router: respx.MockRouter, client: httpx.Client, store: Store
) -> None:
    _mock_all(router)
    _service(client, store).compute(HOME)
    neighbour = HOME.model_copy(update={"lat": HOME.lat + 0.0002})

    commute = _service(client, store).compute(neighbour)

    assert router.calls.call_count == 4  # 2 OSRM + 2 Transitous, first time only
    assert commute.transit_to_centre_min == 24


def test_server_error_gives_none_and_is_retried_next_time(
    router: respx.MockRouter, client: httpx.Client, store: Store
) -> None:
    osrm = router.get(url__startswith=OSRM).mock(return_value=httpx.Response(502))
    router.get(url__startswith=PLAN).mock(return_value=httpx.Response(503))

    commute = _service(client, store).compute(HOME)
    assert (commute.car_to_work_peak_min, commute.transit_to_work_min) == (None, None)

    osrm.mock(return_value=_osrm(600))
    assert _service(client, store).compute(HOME).car_to_work_peak_min


@pytest.mark.parametrize(
    "no_route",
    [
        httpx.Response(200, json={"code": "NoRoute", "routes": []}),
        httpx.Response(400, json={"code": "NoSegment"}),
    ],
)
def test_osrm_no_route_is_cached(
    router: respx.MockRouter,
    client: httpx.Client,
    store: Store,
    no_route: httpx.Response,
) -> None:
    router.get(url__startswith=OSRM).mock(return_value=no_route)
    router.get(url__startswith=PLAN).mock(return_value=_plan(TUESDAY_8, 30))
    _service(client, store).compute(HOME)

    commute = _service(client, store).compute(HOME)

    assert commute.car_to_work_peak_min is None
    osrm_calls = [c for c in router.calls if str(c.request.url).startswith(OSRM)]
    assert len(osrm_calls) == 2


def test_transit_without_any_itinerary_is_cached_as_no_route(
    router: respx.MockRouter, client: httpx.Client, store: Store
) -> None:
    router.get(url__startswith=OSRM).mock(return_value=_osrm(600))
    router.get(url__startswith=PLAN).mock(return_value=_plan(TUESDAY_8))
    _service(client, store).compute(HOME)

    commute = _service(client, store).compute(HOME)

    assert commute.transit_to_work_min is None
    assert len(_plan_calls(router)) == 2


@pytest.mark.parametrize("status", [403, 429])
def test_refused_transitous_is_paused_for_an_hour_while_osrm_goes_on(
    router: respx.MockRouter, client: httpx.Client, store: Store, status: int
) -> None:
    router.get(url__startswith=OSRM).mock(return_value=_osrm(600))
    plan = router.get(url__startswith=PLAN).mock(
        return_value=httpx.Response(status, text="slow down")
    )
    clock = [NOW]
    service = _service(client, store, now=lambda: clock[0])

    first = service.compute(HOME)
    far = HOME.model_copy(update={"lat": HOME.lat + 0.01})
    second = service.compute(far)

    assert len(_plan_calls(router)) == 1
    assert first.car_to_work_peak_min is not None
    assert second.car_to_work_peak_min is not None

    clock[0] = NOW + timedelta(hours=1, minutes=1)
    plan.mock(return_value=_plan(TUESDAY_8, 20))
    assert service.compute(far).transit_to_work_min is not None


def test_network_error_gives_none(
    router: respx.MockRouter, client: httpx.Client, store: Store
) -> None:
    router.get(url__startswith=OSRM).mock(side_effect=httpx.ConnectError("down"))
    router.get(url__startswith=PLAN).mock(side_effect=httpx.ConnectError("down"))

    commute = _service(client, store).compute(HOME)

    assert commute.car_to_work_peak_min is None
    assert commute.transit_to_work_min is None
