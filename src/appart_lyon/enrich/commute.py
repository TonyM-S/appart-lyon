"""Travel times from a listing, with free services, cached on a ~200 m grid.

Car: OSRM (OpenStreetMap routing, no key, no traffic data); its time is multiplied
by `peak_factor` (08:00 to work, 17:30 back) or `offpeak_factor` (10:00).
Transit: Transitous (https://transitous.org, free, no key; TCL timetables) for
Tuesday 08:00 to work and Saturday 20:00 to the centre, Paris time. The time is
the earliest arrival counted from that departure, so waiting is included. Its
usage policy asks for a User-Agent with a contact (set on the shared client) and
light use: two requests per new grid cell.

Results are cached per grid cell and leg. "No route" is cached too (`NO_ROUTE`).
A server or network error gives `None`, not cached, retried for the next listing.
A refused request (401/403/429, quota) pauses that service for an hour.
"""

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from enum import IntEnum
from typing import Protocol
from zoneinfo import ZoneInfo

import httpx

from appart_lyon.config import CommuteSettings, Place, Places
from appart_lyon.models import Commute, GeoPoint

PARIS = ZoneInfo("Europe/Paris")

# Grid cell size: about 200 m in latitude, and in longitude at Lyon's latitude.
CELL_LAT_DEG = 0.0018
CELL_LON_DEG = 0.0026

# Cached in place of minutes when no route exists: permanent, not asked again.
NO_ROUTE = -1.0
REFUSED_PAUSE = timedelta(hours=1)

_TUESDAY, _SATURDAY = 1, 5
_REFUSED = frozenset({401, 403, 429})

logger = logging.getLogger(__name__)


class Leg(IntEnum):
    CAR_TO_WORK_PEAK = 0
    CAR_TO_WORK_OFFPEAK = 1
    CAR_FROM_WORK_PEAK = 2
    TRANSIT_TO_WORK = 3
    TRANSIT_TO_CENTRE = 4


_COMMUTE_FIELD = {
    Leg.CAR_TO_WORK_PEAK: "car_to_work_peak_min",
    Leg.CAR_TO_WORK_OFFPEAK: "car_to_work_offpeak_min",
    Leg.CAR_FROM_WORK_PEAK: "car_from_work_peak_min",
    Leg.TRANSIT_TO_WORK: "transit_to_work_min",
    Leg.TRANSIT_TO_CENTRE: "transit_to_centre_min",
}


class CommuteCache(Protocol):
    def cached_commute(self, cell: tuple[int, int], leg: str) -> float | None: ...

    def save_commute(self, cell: tuple[int, int], leg: str, minutes: float) -> None: ...


def next_departure(now: datetime, weekday: int, hour: int, minute: int) -> datetime:
    """Next time strictly after `now` that is `weekday` at `hour:minute`, Paris time."""
    local_now = now.astimezone(PARIS)
    days_ahead = (weekday - local_now.weekday()) % 7
    candidate = _paris_at(local_now.date() + timedelta(days=days_ahead), hour, minute)
    if candidate <= now:
        candidate = _paris_at(candidate.date() + timedelta(days=7), hour, minute)
    return candidate


def _paris_at(day: date, hour: int, minute: int) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=PARIS)


def grid_cell(lat: float, lon: float) -> tuple[int, int]:
    return round(lat / CELL_LAT_DEG), round(lon / CELL_LON_DEG)


class CommuteService:
    def __init__(
        self,
        client: httpx.Client,
        places: Places,
        cache: CommuteCache,
        settings: CommuteSettings,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client = client
        self._places = places
        self._cache = cache
        self._settings = settings
        self._now = now
        self._paused_until: dict[str, datetime] = {}

    def compute(self, point: GeoPoint) -> Commute:
        cell = grid_cell(point.lat, point.lon)
        values = {leg: self._cache.cached_commute(cell, leg.name) for leg in Leg}
        missing = {leg for leg, value in values.items() if value is None}

        work = self._places.work
        if missing & {Leg.CAR_TO_WORK_PEAK, Leg.CAR_TO_WORK_OFFPEAK}:
            base = self._osrm(point.lat, point.lon, work.lat, work.lon)
            values[Leg.CAR_TO_WORK_PEAK] = _scaled(base, self._settings.peak_factor)
            values[Leg.CAR_TO_WORK_OFFPEAK] = _scaled(
                base, self._settings.offpeak_factor
            )
        if Leg.CAR_FROM_WORK_PEAK in missing:
            back = self._osrm(work.lat, work.lon, point.lat, point.lon)
            values[Leg.CAR_FROM_WORK_PEAK] = _scaled(back, self._settings.peak_factor)
        if Leg.TRANSIT_TO_WORK in missing:
            values[Leg.TRANSIT_TO_WORK] = self._transit(point, work, _TUESDAY, 8, 0)
        if Leg.TRANSIT_TO_CENTRE in missing:
            values[Leg.TRANSIT_TO_CENTRE] = self._transit(
                point, self._places.centre, _SATURDAY, 20, 0
            )

        for leg in missing:
            value = values[leg]
            if value is not None:
                self._cache.save_commute(cell, leg.name, value)
        return Commute.model_validate(
            {
                _COMMUTE_FIELD[leg]: None if value == NO_ROUTE else value
                for leg, value in values.items()
            }
        )

    # --- OSRM ---------------------------------------------------------------

    def _osrm(
        self, from_lat: float, from_lon: float, to_lat: float, to_lon: float
    ) -> float | None:
        if self._paused("osrm"):
            return None
        url = (
            f"{self._settings.osrm_url}/route/v1/driving/"
            f"{from_lon},{from_lat};{to_lon},{to_lat}"
        )
        response = self._get("osrm", url, params={"overview": "false"})
        if response is None:
            return None
        try:
            body = response.json()
        except ValueError:
            body = {}
        code = body.get("code") if isinstance(body, dict) else None
        if code in {"NoRoute", "NoSegment"}:
            return NO_ROUTE
        if response.status_code != 200 or code != "Ok":
            logger.warning("OSRM answered %s %s", response.status_code, code)
            return None
        routes = body.get("routes") or []
        return round(float(routes[0]["duration"]) / 60, 1) if routes else NO_ROUTE

    # --- Transitous -------------------------------------------------------------

    def _transit(
        self, point: GeoPoint, place: Place, weekday: int, hour: int, minute: int
    ) -> float | None:
        if not self._settings.transit_enabled or self._paused("transitous"):
            return None
        departure = next_departure(self._now(), weekday, hour, minute).astimezone(UTC)
        response = self._get(
            "transitous",
            f"{self._settings.transitous_url}/api/v1/plan",
            params={
                "fromPlace": f"{point.lat},{point.lon}",
                "toPlace": f"{place.lat},{place.lon}",
                "time": departure.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "arriveBy": "false",
            },
        )
        if response is None:
            return None
        if response.status_code != 200:
            logger.warning(
                "Transitous answered %s: %s", response.status_code, response.text[:200]
            )
            return None
        try:
            body = response.json()
            minutes = [
                (datetime.fromisoformat(item["endTime"]) - departure).total_seconds()
                / 60
                for item in body.get("itineraries") or []
            ]
            minutes += [
                float(item["duration"]) / 60 for item in body.get("direct") or []
            ]
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("Transitous answer not understood: %s", exc)
            return None
        # An itinerary arriving before the requested departure is not an answer.
        minutes = [value for value in minutes if value > 0]
        return round(min(minutes), 1) if minutes else NO_ROUTE

    # --- Shared -----------------------------------------------------------------

    def _get(
        self,
        service: str,
        url: str,
        params: dict[str, str],
        headers: dict[str, str] | None = None,
    ) -> httpx.Response | None:
        try:
            response = self._client.get(url, params=params, headers=headers, timeout=20)
        except httpx.HTTPError as exc:
            logger.warning("%s unreachable: %s", service, exc)
            return None
        if response.status_code in _REFUSED:
            self._paused_until[service] = self._now() + REFUSED_PAUSE
            logger.error(
                "%s refused the request (%s), paused for %s: %s",
                service,
                response.status_code,
                REFUSED_PAUSE,
                response.text[:300],
            )
            return None
        return response

    def _paused(self, service: str) -> bool:
        until = self._paused_until.get(service)
        return until is not None and self._now() < until


def _scaled(minutes: float | None, factor: float) -> float | None:
    if minutes is None or minutes == NO_ROUTE:
        return minutes
    return round(minutes * factor, 1)
