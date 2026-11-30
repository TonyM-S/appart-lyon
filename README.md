# appart-lyon

Personal bot that hunts for a furnished rental with parking around Lyon. It reads the
alert emails sent by the rental sites, scores each new listing (rent, commute to work,
transit to the centre, surface, energy rating) and sends the best ones to Telegram with a
map and a ready-to-complete message.

The plan behind it: [`plans/2026-11-30-v1-apartment-hunter.md`](plans/2026-11-30-v1-apartment-hunter.md).
Where things stand and how to resume: [`docs/handoff.md`](docs/handoff.md).

## Setup

Requires [uv](https://docs.astral.sh/uv/) (it installs the right Python on its own).

```powershell
uv sync
```

## Development

```powershell
uv run ruff format .
uv run ruff check .
uv run ty check
uv run pytest
```

## Data and services

Commute times and positions come from free public services. Thanks to them:

- Transit times: [Transitous](https://transitous.org), built from the timetables
  listed on [transitous.org/sources](https://transitous.org/sources/) (TCL among them).
- Car times: [OSRM](https://project-osrm.org) on
  [OpenStreetMap](https://www.openstreetmap.org/copyright) data
  (© OpenStreetMap contributors, ODbL).
- Geocoding: [Base Adresse Nationale](https://adresse.data.gouv.fr).
- Maps: [MapLibre GL](https://maplibre.org) with [OpenFreeMap](https://openfreemap.org)
  tiles (© OpenMapTiles, © OpenStreetMap contributors); TCL lines and stops from
  [Grand Lyon open data](https://data.grandlyon.com) (Licence Ouverte).

Requests are few (results are cached per ~200 m cell) and carry a User-Agent
naming this project.

## License

[MIT](LICENSE)
