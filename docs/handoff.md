# Handoff

Living document: what was done, how the code is laid out, and what's left. The plan
it follows is [`plans/2026-11-30-v1-apartment-hunter.md`](../plans/2026-11-30-v1-apartment-hunter.md)
(checkboxes = finished steps).

## Resume on the desktop PC

The desktop PC is the machine that will stay on and run the bot.

1. **Tools:** git, then [uv](https://docs.astral.sh/uv/getting-started/installation/)
   (`winget install --id=astral-sh.uv -e`). uv installs Python 3.13 by itself from
   `.python-version`.
2. **Get the code and check it runs:**
   ```powershell
   git clone https://github.com/TonyM-S/appart-lyon.git
   cd appart-lyon
   git switch main
   uv sync
   uv run pytest
   ```
   Expected: `204 passed`.
3. **Local files (never committed):**
   - `.env` from `.env.example`: IMAP host, user and **app password** of the dedicated
     mailbox, Telegram bot token. Leave `TELEGRAM_CHAT_ID` and `GOOGLE_MAPS_API_KEY`
     empty for now.
   - `config.yaml` from `config.example.yaml`: criteria, places, scoring and the message
     template are already set to the agreed values.
4. **Continue with Claude Code** in that folder: ask it to resume the plan
   (`plans/2026-11-30-v1-apartment-hunter.md`). The execution ledger used so far
   (`.execute-plan/`) is git-ignored and stays on the laptop; every decision it held is
   copied into the session log below.

## Session Log

### 2026-11-30

**Product decisions (with the owner)**

| Topic | Decision |
|---|---|
| Budget | ≤ 800 € charges included (hard), ideal ≤ 650 € |
| Surface | ≥ 30 m² (hard) |
| Furnished | Required (hard) |
| Parking | Required **on the premises** (hard). A listing that doesn't mention parking is excluded. A spot rented nearby does not count. Exception (2026-11-30): SeLoger and Leboncoin block page reads, so their alerts are set to "parking / box" and that filter counts as proof unless the text says "sans parking". |
| Work | Set in `config.yaml` (kept private) |
| Centre | Bellecour |
| Area | Lyon, Villeurbanne and the eastern ring; the score decides, not the city |
| Sources | Alert emails from Leboncoin, SeLoger, Bien'ici, PAP, Logic-Immo, read over IMAP. No scraping of search pages, no automatic sending. |
| Notifications | Telegram: photo map, commute times, parking evidence, message to copy, status buttons |
| LLM | None. Extraction is keyword rules, the message is an editable template. |
| Host | The owner's desktop PC, one process started at login |

**Built** (one commit per plan step; these hashes are from the private history, squashed into the first public commit)

| Step | Commit | What |
|---|---|---|
| 1 | `b71c9b3` | uv project, ruff, ty, pytest, plan |
| 2 | `43e4d81` | `config.yaml` + `.env` loading with clear errors, `RawListing` model |
| 3 | `fb8c579` | SQLite store, URL normalisation, cross-site dedup, status transitions |
| 6 | `1f306a5` | Rule-based extraction: parking (+ evidence), furnished, surface, rent CC, DPE, floor, lift, extras, location hint |
| 7 | `f0b2b4d` | Geocoding with the BAN API (point + precision radius) |
| 9 | `95c7e87` | Hard filters and the score out of 100 |
| 10 | `e5ce31c` | Landlord message from the editable template |
| 4 | `128a0ce` | IMAP ingestion (read-only, UID cursor) + SeLoger parser, tracker links resolved |
| 8 | `b2b0b82` | Commute times: Routes API, 5 legs, ~200 m grid cache |
| 12 | `9233c01` | Telegram card (MarkdownV2), buttons, owner-only callbacks, `/chatid` |

Checks at the end of the session: `204 passed`, `ruff check` and `ty check` clean.

**Live checks**
- BAN: "12 rue Paul Bert, Lyon" → 45.755668, 4.844436 (50 m); "Monplaisir" → Rue Neuve
  de Monplaisir (800 m); "Décines-Charpieu" → town centre (2 km).
- Workplace and Bellecour geocoded with BAN (coordinates in `config.yaml`).

**Decisions taken while coding** (and the cost if they turn out wrong)
- Cross-site duplicate = same city, rent ± 10 €, surface ± 1 m², received within 14 days,
  different site. The title is not used (each site words it differently). *Cost:* a rare
  false duplicate hides one flat; tolerances are constants at the top of `store.py`.
- URL normalisation drops the fragment and tracking parameters (`utm_*`, `at_*`,
  `xtor`), keeps other query parameters. *To check against real alert emails (step 4).*
- Unknown rent, surface or furnishing do not reject: they score half points and are
  flagged. Unknown parking does reject (owner's rule).
- Extras (5 points) = 4 equal items: outdoor space, easy access (floor ≤ 2 or lift),
  quiet, bright.
- Each step adds its own config section and models (schedule at step 13, page fetch at
  step 5, commute cache at step 8), so nothing unused sits in the code.
- No Makefile (`make` is not standard on Windows): commands are in the README.

### 2026-11-30 (desktop PC)

- Resumed on the desktop PC. uv inside the Claude desktop app needs
  `UV_PYTHON_INSTALL_DIR` outside `AppData\Roaming` (the app virtualises that folder).
- `.env` filled by the owner; IMAP login and Telegram bot checked live.
- Steps 4, 8, 12 built (table above), then a whole-branch review: fixed a failed IMAP
  fetch skipping an email, duplicate cards when a tracker link failed to resolve, and
  repeated Routes API calls (no-route cached, 1 h pause after a 4xx).
- Deferred minors from the review: decimal rents (`650,00 €`) parse wrong in the
  SeLoger parser; sender not authenticated (spoofed `From`); migrations not atomic;
  no 4096-char guard on the card; no age cutoff on the first mailbox read; button
  with empty data never answered.

- Commute times are free and keyless: OSRM for the car (no traffic data, x1.4 peak /
  x1.1 off-peak, `commute` in config.yaml) and Transitous for TCL. Google Routes was
  dropped (paid account), Navitia too (freemium ended). Transitous' policy requires
  open-source code, a User-Agent with a contact, attribution (README) and light use.

## Code Architecture

Python 3.13, uv, pydantic v2, httpx, SQLite (stdlib). Pure logic is separated from I/O;
external services sit behind small classes taking an `httpx.Client`, mocked in tests
with `respx`.

```
alert emails ─► [4 parsers ⏳] ─► RawListing ─► store.add() ✅ (dedup)
                                                   │
                       [5 page fetch ⏳] ─► extract_details() ✅ ─► ListingDetails
                                                   │
                                Geocoder.locate() ✅ ─► GeoPoint
                                                   │
                                 [8 commute ⏳] ─► Commute
                                                   │
                 reject_reasons() / score_listing() ✅ ─► Score
                                                   │
           render_message() ✅ + [11 map ⏳] ─► [12 Telegram ⏳] ─► status in store
```

| Module | Role | Main entry points |
|---|---|---|
| `config.py` | YAML config and `.env` secrets, validated | `load_config(path)`, `load_secrets()`, `ConfigError` |
| `models.py` | Shared domain models and enums | `RawListing`, `ListingDetails`, `LocationHint`, `GeoPoint`, `Commute`, `Site`, `ListingStatus`, `ParkingStatus` |
| `store.py` | SQLite persistence, dedup, statuses | `Store(path)` (context manager): `add()`, `get()`, `set_status()`, `count()`; `normalize_url()`, `city_key()` |
| `enrich/extract.py` | French keyword/regex rules | `extract_details(title, description)`, `normalize_text()` |
| `enrich/geocode.py` | BAN client | `Geocoder(client).locate(hint, city)` |
| `scoring.py` | Hard filters and score (pure) | `reject_reasons()`, `score_listing()`, `should_notify()` |
| `message.py` | Landlord message | `render_message(raw, details, message_config)` |

Tests mirror `src/` in `tests/`. Commands: `uv run ruff format .`, `uv run ruff check .`,
`uv run ty check`, `uv run pytest`.

## Data Architecture

**`config.yaml`** (template: `config.example.yaml`)
- `criteria`: `max_rent_cc`, `ideal_rent_cc`, `min_surface_m2`, `furnished_required`.
- `places`: `work` and `centre`, each with name, address, lat, lon.
- `scoring`: `notify_threshold` (60), `rent_weight`, linear components
  `car_to_work_peak`, `transit_to_centre`, `surface`, `transit_to_work` (each
  `weight`, `best`, `worst`), `dpe_weight`, `extras_weight`. Weights must sum to 100.
- `message`: `template` (placeholders `{bien}` and `{dossier}` only), `dossier_url`.

**`.env`** (template: `.env.example`): `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD`,
`TELEGRAM_BOT_TOKEN`, optional `TELEGRAM_CHAT_ID`, optional `GOOGLE_MAPS_API_KEY`.

**SQLite** (schema version in `PRAGMA user_version`, currently 1)
- `listings`: `id`, `url_key` (unique, normalised URL), `site`, `url`, `title`,
  `rent_cc`, `surface_m2`, `city`, `city_key`, `received_at` (ISO 8601),
  `received_ts` (epoch, for windows), `status`, `duplicate_of`.
- Status transitions: `new → filtered | notified`, `notified → contacted | dismissed`,
  `contacted → dismissed`. `duplicate` is set at insert and final.
- Planned: `commute_cache` (step 8), `events` (step 13, heartbeat counts).

**Score** (out of 100): rent 30, car to work at peak 30, transit to Bellecour 15,
surface 10, DPE 5, transit to work 5, extras 5. Missing data = half the component's
points, listed in `Score.missing`.

## Remaining Work

**Owner**
- [ ] On the desktop PC: `.env` and `config.yaml` (see "Resume on the desktop PC").
- [ ] Send one message to the Telegram bot (gives the chat id).
- [ ] Keep the alert emails in the mailbox; ideally one from each site.
- [ ] DossierFacile: once validated, put the link in `config.yaml` → `message.dossier_url`.

**Plan steps left** (details and tests in the plan)
- [ ] 4b. Parsers for Leboncoin, Bien'ici, PAP, Logic-Immo: one each as their first
  real alert arrives (only SeLoger had sent one on 2026-11-30).
- [ ] 5. Listing page fetch with Playwright (needs a Chromium download, about 150 to
  200 MB), polite rate limit, block detection, degraded mode.
- [ ] 11. Map PNG: MapLibre + OpenFreeMap tiles + TCL lines (data.grandlyon.com, GTFS
  shapes from transport.data.gouv.fr as fallback), screenshot with Playwright.
- [ ] 13. App loop: drive enrichment/notification from `status='new'` rows (not from
  the ingest report), so a crash between storing and notifying loses nothing.
  Call `with_alert_parking()` after extraction (SeLoger/Leboncoin pages can't be
  read: their alert's parking filter is trusted, owner's decision 2026-11-30). App loop (every 5 min, 07:00–23:30, night queue), 19:00 heartbeat with the
  count of "parking not mentioned" exclusions, Task Scheduler autostart on the desktop PC.
- [ ] 14. Dry run on the real mailbox; build the extraction regression set from real
  listings; tune the threshold.

**Watch points**
- Parking phrasing missed by the rules → silent exclusion. Each miss found becomes a
  rule and a test.
- Leboncoin may block page reads even at low volume → degraded mode, more "unknown"
  parking.
- Duplicate tolerances (± 10 €, ± 1 m²) may need tuning once real data flows.

**V1.1 (after the critical path)**
- [ ] Rent-control check for Lyon and Villeurbanne.
- [ ] Agency fee cap check, scam heuristics, DPE F warning wording.
- [ ] Application follow-up (visits, reminder after 48 h), daily market digest.
