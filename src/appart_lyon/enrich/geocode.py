"""Locate listings with the French national address API (BAN, no key needed)."""

import logging
from typing import Any

import httpx

from appart_lyon.models import GeoPoint, LocationHint, LocationPrecision

BAN_SEARCH_URL = "https://api-adresse.data.gouv.fr/search/"

# Only results in the Rhône department are trusted.
_DEPARTMENT_PREFIX = "69"
_MIN_SCORE = 0.4
_RESULT_LIMIT = 5
_CITY_RADIUS_M = 2000

_HINT_RADIUS_M = {
    LocationPrecision.ADDRESS: 50,
    LocationPrecision.STREET: 300,
    LocationPrecision.NEIGHBOURHOOD: 800,
}
_RESULT_TYPE_RADIUS_M = {
    "housenumber": 50,
    "street": 300,
    "locality": 800,
    "municipality": _CITY_RADIUS_M,
}

logger = logging.getLogger(__name__)


class Geocoder:
    """Turns a listing's location hint and city into a point with a radius."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def locate(self, hint: LocationHint | None, city: str | None) -> GeoPoint | None:
        """Most precise trustworthy position, or `None` if nothing can be found.

        Tries the hint first (with the city appended), then the city centre.
        Network or service failures are logged and treated as "not found".
        """
        if hint is not None:
            query = f"{hint.text}, {city}" if city else hint.text
            point = self._search(query, min_radius_m=_HINT_RADIUS_M[hint.precision])
            if point is not None:
                return point
        if city:
            return self._search(
                city, min_radius_m=_CITY_RADIUS_M, result_type="municipality"
            )
        return None

    def _search(
        self, query: str, *, min_radius_m: int, result_type: str | None = None
    ) -> GeoPoint | None:
        params = {"q": query, "limit": str(_RESULT_LIMIT)}
        if result_type is not None:
            params["type"] = result_type
        try:
            response = self._client.get(BAN_SEARCH_URL, params=params)
            response.raise_for_status()
            features = response.json()["features"]
            return self._first_trustworthy(features, min_radius_m)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Geocoding failed for %r: %s", query, exc)
            return None

    @staticmethod
    def _first_trustworthy(
        features: list[dict[str, Any]], min_radius_m: int
    ) -> GeoPoint | None:
        for feature in features:
            properties = feature["properties"]
            if properties["score"] < _MIN_SCORE:
                continue
            if not str(properties.get("postcode", "")).startswith(_DEPARTMENT_PREFIX):
                continue
            lon, lat = feature["geometry"]["coordinates"]
            type_radius = _RESULT_TYPE_RADIUS_M.get(properties["type"], _CITY_RADIUS_M)
            return GeoPoint(
                lat=lat,
                lon=lon,
                radius_m=max(min_radius_m, type_radius),
                label=properties["label"],
            )
        return None
