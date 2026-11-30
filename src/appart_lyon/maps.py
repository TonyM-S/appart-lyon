"""The map image sent with each card: the listing, nearby TCL lines and stations.

Network data comes from the Grand Lyon open data portal (metro, funicular and tram
lines with their official colours, and stops), downloaded once and refreshed
monthly. The map itself is an HTML page with MapLibre GL and OpenFreeMap vector
tiles (both free, no key), screenshotted by the headless browser.
"""

import json
import logging
import math
import re
import time
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Protocol

import httpx

from appart_lyon.config import Place, Places
from appart_lyon.models import Analysis, GeoPoint

MAPLIBRE_VERSION = "4.7.1"
STYLE_URL = "https://tiles.openfreemap.org/styles/positron"
WFS_URL = "https://data.grandlyon.com/geoserver/sytral/ows"
_TYPENAMES = {
    "metro": "sytral:tcl_sytral.tcllignemf_2_0_0",
    "tram": "sytral:tcl_sytral.tcllignetram_2_0_0",
    "stops": "sytral:tcl_sytral.tclarret",
}
# Metro A-D, funiculars F1-F2, trams T1, T2...: the lines drawn and labelled.
_RAIL_CODE = re.compile(r"^(?:[A-D]|F[12]|T\d+)$")
_EARTH_RADIUS_M = 6_371_000
NEAR_RADIUS_M = 1_500
STATION_LIMIT = 8
NEIGHBOURHOOD_M = 1_200

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Line:
    code: str
    colour: str
    paths: tuple[tuple[tuple[float, float], ...], ...]
    """Each path is a sequence of (lon, lat)."""


@dataclass(frozen=True, slots=True)
class Station:
    name: str
    lat: float
    lon: float
    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Network:
    lines: tuple[Line, ...]
    stations: tuple[Station, ...]


def parse_network(
    line_collections: list[dict[str, Any]], stops: dict[str, Any]
) -> Network:
    lines: list[Line] = []
    for collection in line_collections:
        for feature in collection.get("features", []):
            props = feature.get("properties") or {}
            geometry = feature.get("geometry") or {}
            if props.get("type_trace") != "NOM":
                continue
            raw_paths = geometry.get("coordinates") or []
            if geometry.get("type") == "LineString":
                raw_paths = [raw_paths]
            paths = tuple(
                tuple((float(x), float(y)) for x, y, *_ in path) for path in raw_paths
            )
            lines.append(Line(str(props["ligne"]), str(props["couleur_hex"]), paths))

    grouped: dict[str, tuple[list[tuple[float, float]], set[str]]] = {}
    for feature in stops.get("features", []):
        props = feature.get("properties") or {}
        codes = {
            entry.split(":")[0]
            for entry in str(props.get("desserte") or "").split(",")
            if entry
        }
        rail = {code for code in codes if _RAIL_CODE.match(code)}
        if not rail:
            continue
        lon, lat = feature["geometry"]["coordinates"][:2]
        points, names = grouped.setdefault(str(props["nom"]), ([], set()))
        points.append((float(lon), float(lat)))
        names.update(rail)
    stations = tuple(
        Station(
            name=name,
            lat=sum(lat for _, lat in points) / len(points),
            lon=sum(lon for lon, _ in points) / len(points),
            lines=tuple(sorted(codes)),
        )
        for name, (points, codes) in grouped.items()
    )
    return Network(tuple(lines), stations)


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Equirectangular distance: accurate to well under 1 % at city scale."""
    mean_lat = math.radians((lat1 + lat2) / 2)
    x = math.radians(lon2 - lon1) * math.cos(mean_lat)
    y = math.radians(lat2 - lat1)
    return math.hypot(x, y) * _EARTH_RADIUS_M


def lines_near(network: Network, lat: float, lon: float, radius_m: float) -> set[str]:
    return {
        line.code
        for line in network.lines
        if any(
            distance_m(lat, lon, y, x) <= radius_m
            for path in line.paths
            for x, y in path
        )
    }


def stations_near(
    network: Network, lat: float, lon: float, radius_m: float, limit: int
) -> list[Station]:
    by_distance = sorted(
        (distance_m(lat, lon, s.lat, s.lon), s.name, s) for s in network.stations
    )
    return [s for d, _, s in by_distance if d <= radius_m][:limit]


def build_map_html(
    position: GeoPoint, work: Place, centre: Place, network: Network | None
) -> str:
    network = network or Network((), ())
    near = lines_near(network, position.lat, position.lon, NEAR_RADIUS_M)
    stations = stations_near(
        network, position.lat, position.lon, NEAR_RADIUS_M, STATION_LIMIT
    )
    pins = [{"name": p.name, "lon": p.lon, "lat": p.lat} for p in (work, centre)]
    # At least the walkable neighbourhood around the listing stays in view.
    pad_lat = max(position.radius_m, NEIGHBOURHOOD_M) / 111_000
    pad_lon = pad_lat / math.cos(math.radians(position.lat))
    lons = [position.lon - pad_lon, position.lon + pad_lon, work.lon, centre.lon]
    lats = [position.lat - pad_lat, position.lat + pad_lat, work.lat, centre.lat]
    data = {
        "lines": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "MultiLineString",
                        "coordinates": [list(map(list, path)) for path in line.paths],
                    },
                    "properties": {
                        "code": line.code,
                        "colour": line.colour,
                        "near": line.code in near,
                    },
                }
                for line in network.lines
            ],
        },
        "stations": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [s.lon, s.lat]},
                    "properties": {"label": f"{s.name} ({', '.join(s.lines)})"},
                }
                for s in stations
            ],
        },
        "listing": {
            "lon": position.lon,
            "lat": position.lat,
            "radius_m": position.radius_m,
        },
        "pins": pins,
        "bounds": [min(lons), min(lats), max(lons), max(lats)],
    }
    # "<" escaped so no name can close the <script> element.
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return (
        _TEMPLATE.replace("__VERSION__", MAPLIBRE_VERSION)
        .replace("__STYLE__", STYLE_URL)
        .replace("__DATA__", payload)
    )


class TclNetworkSource:
    """Downloads the TCL network once, keeps it on disk, refreshes it monthly."""

    def __init__(
        self,
        client: httpx.Client,
        cache_dir: Path,
        max_age: timedelta = timedelta(days=30),
    ) -> None:
        self._client = client
        self._file = cache_dir / "tcl_network.json"
        self._max_age = max_age

    def load(self) -> Network | None:
        if self._file.exists():
            age = time.time() - self._file.stat().st_mtime
            if age < self._max_age.total_seconds():
                return self._read()
        try:
            network = self._download()
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning("TCL network download failed (%s)", exc)
            return self._read() if self._file.exists() else None
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._file.write_text(json.dumps(asdict(network)), "utf-8")
        return network

    def _download(self) -> Network:
        collections = {
            name: self._fetch(typename) for name, typename in _TYPENAMES.items()
        }
        return parse_network(
            [collections["metro"], collections["tram"]], collections["stops"]
        )

    def _fetch(self, typename: str) -> dict[str, Any]:
        response = self._client.get(
            WFS_URL,
            params={
                "SERVICE": "WFS",
                "VERSION": "2.0.0",
                "request": "GetFeature",
                "typename": typename,
                "outputFormat": "application/json",
                "SRSNAME": "EPSG:4326",
            },
            timeout=120,
        )
        response.raise_for_status()
        return response.json()

    def _read(self) -> Network:
        raw = json.loads(self._file.read_text("utf-8"))
        return Network(
            lines=tuple(
                Line(
                    line["code"],
                    line["colour"],
                    tuple(tuple((x, y) for x, y in path) for path in line["paths"]),
                )
                for line in raw["lines"]
            ),
            stations=tuple(
                Station(s["name"], s["lat"], s["lon"], tuple(s["lines"]))
                for s in raw["stations"]
            ),
        )


class HtmlRenderer(Protocol):
    def render_html(self, html: str, width: int, height: int) -> bytes: ...


class MapMaker:
    """Renders and saves the map of a listing to send. Called on the scan thread."""

    def __init__(
        self,
        renderer: HtmlRenderer,
        source: TclNetworkSource,
        places: Places,
        out_dir: Path,
    ) -> None:
        self._renderer = renderer
        self._source = source
        self._places = places
        self._out_dir = out_dir

    def __call__(self, listing_id: int, analysis: Analysis) -> Path | None:
        if analysis.position is None:
            return None
        html = build_map_html(
            analysis.position,
            self._places.work,
            self._places.centre,
            self._source.load(),
        )
        image = self._renderer.render_html(html, width=1280, height=960)
        self._out_dir.mkdir(parents=True, exist_ok=True)
        path = self._out_dir / f"{listing_id}.jpg"
        path.write_bytes(image)
        return path


_TEMPLATE = """<!doctype html>
<html><head><meta charset="utf-8">
<link rel="stylesheet"
  href="https://unpkg.com/maplibre-gl@__VERSION__/dist/maplibre-gl.css">
<script src="https://unpkg.com/maplibre-gl@__VERSION__/dist/maplibre-gl.js"></script>
<style>
  html, body, #map { margin: 0; width: 100%; height: 100%; }
  .pin { font: 600 15px/1.2 sans-serif; background: #fff; border: 2px solid #222;
         border-radius: 6px; padding: 3px 7px; white-space: nowrap;
         box-shadow: 0 1px 4px rgba(0,0,0,.35); }
  .home { font-size: 30px; line-height: 1; filter: drop-shadow(0 1px 2px #000); }
  .credit { position: absolute; right: 0; bottom: 0; z-index: 2;
            font: 11px sans-serif; background: rgba(255,255,255,.8); padding: 2px 5px; }
</style></head>
<body><div id="map"></div>
<div class="credit">© OpenFreeMap © OpenMapTiles © OpenStreetMap contributors
  · TCL: Grand Lyon open data</div>
<script>
const DATA = __DATA__;
window.mapState = "loading";

function circle(lon, lat, radius) {
  const points = [];
  for (let i = 0; i <= 64; i++) {
    const a = (i / 64) * 2 * Math.PI;
    const dy = (radius * Math.sin(a)) / 111000;
    const dx = (radius * Math.cos(a)) / (111000 * Math.cos(lat * Math.PI / 180));
    points.push([lon + dx, lat + dy]);
  }
  return {type: "Feature", geometry: {type: "Polygon", coordinates: [points]}};
}

function marker(map, className, text, lon, lat) {
  const el = document.createElement("div");
  el.className = className;
  el.textContent = text;
  new maplibregl.Marker({element: el}).setLngLat([lon, lat]).addTo(map);
}

try {
  const map = new maplibregl.Map({
    container: "map", style: "__STYLE__", attributionControl: false,
    bounds: DATA.bounds, fitBoundsOptions: {padding: 90}, preserveDrawingBuffer: true,
  });
  map.on("error", (e) => { window.mapError = String(e.error && e.error.message); });
  map.on("load", () => {
    map.addSource("lines", {type: "geojson", data: DATA.lines});
    map.addLayer({id: "lines-far", type: "line", source: "lines",
      filter: ["!", ["get", "near"]],
      paint: {"line-color": ["get", "colour"], "line-width": 2.5,
              "line-opacity": 0.45}});
    map.addLayer({id: "lines-near", type: "line", source: "lines",
      filter: ["get", "near"],
      paint: {"line-color": ["get", "colour"], "line-width": 7}});
    const l = DATA.listing;
    if (l.radius_m >= 150) {
      map.addSource("area", {type: "geojson", data: circle(l.lon, l.lat, l.radius_m)});
      map.addLayer({id: "area", type: "fill", source: "area",
        paint: {"fill-color": "#d62828", "fill-opacity": 0.12}});
      map.addLayer({id: "area-edge", type: "line", source: "area",
        paint: {"line-color": "#d62828", "line-width": 2, "line-dasharray": [2, 2]}});
    }
    map.addSource("stations", {type: "geojson", data: DATA.stations});
    map.addLayer({id: "stations", type: "circle", source: "stations",
      paint: {"circle-radius": 6, "circle-color": "#fff",
              "circle-stroke-color": "#222", "circle-stroke-width": 2}});
    map.addLayer({id: "station-labels", type: "symbol", source: "stations",
      layout: {"text-field": ["get", "label"], "text-font": ["Noto Sans Bold"],
               "text-size": 14, "text-offset": [0, 1.3], "text-anchor": "top"},
      paint: {"text-color": "#111", "text-halo-color": "#fff", "text-halo-width": 2}});
    for (const p of DATA.pins) { marker(map, "pin", p.name, p.lon, p.lat); }
    marker(map, "home", "🏠", l.lon, l.lat);
    map.once("idle", () => { window.mapState = "ready"; });
  });
} catch (e) {
  window.mapState = "failed: " + e.message;
}
</script></body></html>
"""
