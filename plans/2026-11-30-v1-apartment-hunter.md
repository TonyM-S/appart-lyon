# V1 — Lyon apartment hunter

## Goal

Find a furnished rental with parking near Lyon before a new job east of Lyon starts in
early January 2027. A bot running on the owner's desktop PC reads listing alerts from the rental
sites every few minutes, enriches and scores each new listing, and sends the good ones to
Telegram with a map, commute times and a ready-to-send message. The owner then contacts the
landlord manually, in about 10 seconds.

Deadline pressure: about 5 weeks, Christmas included. V1 must be usable within days, so
anything not on the critical path is pushed to "Out of scope".

## Context

New standalone project (empty git repo).
Nothing to reuse; conventions come from the owner's global defaults (Python, uv, ruff,
pytest, pydantic, `src/` layout, strict typing, tests first, one commit per step).

### Search criteria (decided with the owner)

| Criterion | Rule |
|---|---|
| Rent | **≤ 800 € charges included** (hard). Ideal ≤ 650 €. |
| Surface | **≥ 30 m²** (hard). More is a bonus. |
| Furnished | **Required** (hard). |
| Parking | **Required, on the premises** (hard). A spot rented nearby does not count. |
| Work | Set in `config.yaml` (kept private). |
| "Centre de Lyon" | Where it's lively: **Bellecour** by default (configurable coordinates). |
| Area | Lyon + Villeurbanne + eastern ring (Bron, Vaulx-en-Velin, Chassieu, Décines, Meyzieu, Saint-Priest, Genas…). The score, not the city, decides. |

### Hard constraints and decisions

- **No scraping of search result pages.** Leboncoin and SeLoger run aggressive anti-bot
  protection (DataDome) and their terms forbid it. Input is the **email alerts** the sites
  send for saved searches, read from a dedicated mailbox over IMAP.
- **No automated sending** from the owner's site accounts (terms of service, ban risk).
  The bot drafts; the owner sends.
- **Listing detail pages** are opened one by one, at most a few per hour, with a real
  browser (Playwright). If a site blocks it, the bot degrades gracefully: the notification
  still goes out with the email data only and a "details not verified" tag.
- Runs on the owner's **Windows desktop PC**: one long-running process started at login.
  Telegram uses long polling, so no port is opened on the router. When the PC is off,
  nothing runs; the alerts pile up in the mailbox and are processed on the next start.

## Approach

```
IMAP mailbox ──► email parsers (one per site) ──► RawListing
                                                     │  dedup (URL, then fingerprint)
                                                     ▼
                         listing page fetch (Playwright, polite, optional)
                                                     │
                                                     ▼
                         rule-based extraction ──► ListingDetails (parking + evidence,
                                                     │      furnished, surface, DPE, rent CC, location hint…)
                                                     ▼
                         geocoding (BAN) ──► point + precision radius
                                                     │
                                                     ▼
                         commute times (Google Routes, cached on a ~200 m grid)
                                                     │
                                                     ▼
                         hard filters ──► score 0–100 (pure functions)
                                                     │  score ≥ threshold
                                                     ▼
                         message template + map PNG (MapLibre in headless browser)
                                                     │
                                                     ▼
                         Telegram: photo + card + inline buttons ──► status in SQLite
```

### Key choices

| Concern | Choice | Why / rejected alternative |
|---|---|---|
| Language & tooling | Python 3.13+, uv, ruff, pytest, pydantic v2, strict type checking | Owner's default stack. |
| Storage | SQLite (stdlib `sqlite3`) | One file, zero ops. An ORM would be overkill. |
| Email | `imaplib` (stdlib) over IMAPS, app password in `.env` | Gmail API OAuth is heavier for no gain here. |
| Page fetch | Playwright (Chromium), random 20–60 s spacing, max ~20 pages/h | `httpx` alone gets blocked by DataDome immediately. |
| Extraction | **Rule-based**: French keyword and regex rules, pure functions. Parking needs a positive match ("place de parking", "parking en sous-sol", "box", "garage", "stationnement privatif"…) not cancelled by a negative one ("sans parking", "stationnement facile", "parking public", "possibilité de louer"…). The matched sentence is kept as evidence and shown on the card. | Owner's choice: no LLM API key. Rejected: Claude API (cost, extra key). Rules are less subtle, hence the evidence on the card and a regression set of real listings. |
| Message | **Generic template** (string formatting) filled with listing facts, which the owner completes and sends. | Owner's choice: the message is always reviewed by hand anyway. |
| Geocoding | BAN (`api-adresse.data.gouv.fr`), free, no key | French government geocoder, accurate for addresses and neighbourhoods. |
| Commute times | Google Maps **Routes API**: `DRIVE` with `TRAFFIC_AWARE_OPTIMAL` and a future `departureTime` (predicted traffic) + `TRANSIT` | Only mainstream API with both predicted traffic and TCL transit. Rejected: OSRM (no traffic), self-hosted OpenTripPlanner (too much setup for 5 weeks). |
| Map | HTML template with **MapLibre GL** + **OpenFreeMap** vector tiles (free, no key) + TCL lines GeoJSON, screenshotted to PNG by Playwright | Looks far better than raster static-map libraries, and reuses Playwright. TCL line geometry from data.grandlyon.com, falling back to GTFS `shapes.txt` from transport.data.gouv.fr. |
| Notifications | Telegram bot, `python-telegram-bot` (async, long polling, JobQueue for the scan loop) | Simplest option with images and inline buttons. One process does both the scan loop and the button callbacks. |
| Config | `config.yaml` (criteria, weights, places, schedule) validated by pydantic + `.env` for secrets | Tweak scoring without touching code. |

### Commute times computed per listing

| Leg | Mode | Departure |
|---|---|---|
| → work | Car | Tuesday 08:00 (peak) |
| → work | Car | Tuesday 10:00 (off-peak) |
| work → home | Car | Tuesday 17:30 (peak) |
| → work | TCL | Tuesday 08:00 |
| → Bellecour | TCL | Saturday 20:00 |

Results are cached by grid cell (~200 m), so most listings cost zero API calls after the
first days.

### Hard filters (listing dropped, kept in DB with the reason)

- Rent CC > 800 €, surface < 30 m², not furnished.
- Parking: `absent` or `unknown` (listing says nothing about it) → dropped. Decided with
  the owner.
- DPE G (renting it out is illegal since 2025-01-01).
- Already seen (same URL, or same fingerprint from another site).

### Score (0–100, weights in config)

| Component | Points | Rule |
|---|---|---|
| Rent CC | 30 | ≤ 650 € → 30, linear down to 0 at 800 € |
| Car to work at peak | 30 | ≤ 15 min → 30, linear down to 0 at 45 min |
| TCL to Bellecour | 15 | ≤ 20 min → 15, linear down to 0 at 50 min |
| Surface | 10 | 30 m² → 0, linear up to 10 at ≥ 45 m² |
| DPE | 5 | A–C 5, D 3, E 1, F 0 |
| TCL to work | 5 | ≤ 35 min → 5, 0 at 70 min (backup if the car is off the road) |
| Extras | 5 | Balcony/terrace, lift if ≥ 3rd floor, quiet, bright (keyword rules) |

Notification threshold: **60** (configurable). Missing data (for example, no commute time)
scores the component at half points and is flagged on the card.

### Notification card

```
🏠 87/100 · Studio meublé 34 m² · Bron
💶 690 € CC  🅿️ Parking ✅  ⚡ DPE D  🏢 2e étage
🅿️ « …avec place de parking en sous-sol sécurisée… »
🚗 work 12 min (creuse) · 21 min (pointe 8h) · retour 19 min
🚋 TCL work 38 min · Bellecour 24 min
📍 Position ≈ 300 m · LBC · il y a 4 min
[map PNG]
✉️ Message (tap to copy)
[Ouvrir l'annonce] [Copier le message] [Contacté ✅] [Pas intéressé]
```

The map shows the listing (point, or a circle when the location is approximate), the metro
and tram lines near it in their official colours, the closest stops labelled, and work
and Bellecour as reference pins.

## Affected files

All new.

- `pyproject.toml`, `uv.lock`, `.gitignore`, `.env.example`, `config.example.yaml`, `README.md`
- `src/appart_lyon/config.py` — pydantic settings (`.env`) + `config.yaml` model
- `src/appart_lyon/models.py` — `RawListing`, `ListingDetails`, `Commute`, `ScoredListing`, enums
- `src/appart_lyon/store.py` — SQLite schema, migrations, dedup, status updates
- `src/appart_lyon/ingest/imap.py` — fetch unseen alert emails
- `src/appart_lyon/ingest/parsers/{leboncoin,seloger,bienici,pap,logicimmo}.py` — email → `RawListing` list
- `src/appart_lyon/enrich/page.py` — Playwright page fetch + text extraction, rate limiter
- `src/appart_lyon/enrich/extract.py` — rule-based extraction (keywords, regex)
- `src/appart_lyon/enrich/geocode.py` — BAN client
- `src/appart_lyon/enrich/commute.py` — Google Routes client + grid cache
- `src/appart_lyon/scoring.py` — hard filters + score (pure)
- `src/appart_lyon/message.py` — message template
- `src/appart_lyon/map/render.py` + `map/template.html` + `data/tcl/*.geojson` — map PNG
- `src/appart_lyon/notify/telegram.py` — card formatting, sending, button callbacks
- `src/appart_lyon/app.py` — pipeline orchestration + scan job + entry point
- `scripts/install-autostart.ps1` — Windows Task Scheduler entry at login
- `tests/…` mirroring `src/`, `tests/fixtures/emails/*.eml` (anonymised real alerts)

## Steps

Each step: tests first from its behaviours, then code, `ruff check`, type check and `pytest`
green, one commit.

- [x] 1. **Scaffold** (python-project skill): uv project, `src/` layout, ruff, strict type
  checker, pytest, `.gitignore` (`.env`, `config.yaml`, `*.db`, `data/cache/`), README with
  setup steps.
- [x] 2. **Config & models.** `config.yaml` + `.env` loading, validation errors are clear.
  *Tests:* valid example loads; missing secret → explicit error naming the variable;
  weights not summing to 100 → error.
- [x] 3. **Store.** Table `listings` (unique normalised URL), schema versioned with
  `PRAGMA user_version`; `commute_cache` and `events` are added by steps 8 and 13. Dedup by
  normalised URL, then cross-site fingerprint: same city, rent ± 10 €, surface ± 1 m²,
  received within 14 days, different site. (The title was dropped from the fingerprint:
  each site words it differently, so it would defeat cross-site matching.)
  *Tests:* same URL twice → one row; same flat on two sites → second marked duplicate;
  status transitions (new → notified → contacted/dismissed).
- [x] 4. **IMAP ingestion + first parsers.** ⚠️ Needs real alert emails (see owner actions).
  Parsers for the sites whose emails have arrived, others added as they come.
  *(Done for SeLoger, the only site whose alert had arrived. The mailbox is read
  read-only with `BODY.PEEK`; progress is a UID cursor in the store, not the "seen"
  flag. SeLoger links are click-trackers, resolved with one request to the real
  listing URL. Leboncoin, Bien'ici, PAP and Logic-Immo parsers: add one each as their
  first alert arrives.)*
  *Tests:* each fixture `.eml` → expected listings (title, rent, city, URL); unknown sender
  → ignored and logged; malformed email → skipped, never crashes the loop.
- [x] 5. **Listing page fetch.** Playwright, polite spacing, per-site enable flag, block
  detection (captcha / 403) → `blocked` result, not an exception.
  *(Live: SeLoger answered 403 + DataDome captcha to headless Chromium on the first
  page, so `seloger` and `leboncoin` are off by default; nothing is done to get past
  the protection. A blocked site is paused 6 h. Description = longest JSON-LD
  `description`, else the page text. Chromium lives in `~/.cache/ms-playwright`.
  The FETCHED path on a real PAP / Bien'ici / Logic-Immo page is still to check once
  their alerts arrive.)*
  *Tests:* rate limiter spacing; blocked page → degraded path (with a mocked browser).
- [x] 6. **Rule-based extraction.** *(Regression set on real listings: collected at
  step 14, once real texts flow.)* `ListingDetails` from title + description: parking
  (`yes`/`no`/`unknown` + evidence sentence), furnished, surface, rent CC (rent + charges
  when split), DPE letter, floor, lift, extras, best location hint (address / street /
  neighbourhood / city). Accent- and case-insensitive matching.
  *Tests:* one case per positive and negative parking phrase, including the traps
  ("stationnement facile dans la rue", "parking possible en supplément à 50 m", "sans
  parking"); rent "650 € + 60 € de charges" → 710 CC; DPE in several spellings; no match →
  `unknown`, never a guess. Plus a regression set of ~20 real listing texts collected during
  the dry run, with the expected fields.
- [x] 7. **Geocoding.** BAN lookup on the location hint, restricted to Rhône; returns point +
  precision radius (address 50 m, street 300 m, neighbourhood 800 m, city 2 km).
  *Tests:* each precision level (mocked HTTP); no result → city centroid with 2 km radius.
- [x] 8. **Commute times.** Routes API for the 5 legs, grid cache, next-weekday date logic.
  *(Mocked tests only: no API key yet. Without a key every leg is `None` and no call
  is made. `tzdata` added so Paris time works on Windows.)*
  *Tests:* cache hit makes no HTTP call; departure dates always in the future and on the
  right weekday; API error → `None` legs, not a crash.
- [x] 9. **Filters + score.** Pure functions from the tables above.
  *Tests:* one test per hard filter; boundary values (650, 800, 30 m², 15/45 min); missing
  data → half points; DPE G dropped.
- [x] 10. **Message template.** Short, polite, generic French message, template in
  `config.yaml` so the owner can edit the wording: greeting, interest in "votre
  {type} de {surface} m² à {city}", start of a new job nearby, the
  DossierFacile link, a visit request, and a `[à compléter]` marker for the personal touch.
  *Tests:* placeholders filled from the listing; missing surface or city → the sentence
  still reads correctly; empty dossier link → sentence omitted, not a broken link; unknown
  placeholder in the template → config error at startup.
- [x] 11. **Map render.** TCL GeoJSON downloaded once into `data/tcl/`, HTML template,
  Playwright screenshot 1280×960, lines near the listing highlighted, stops labelled.
  *Tests:* GeoJSON filtering by distance (pure); render smoke test produces a non-empty
  PNG. Visual check: screenshots of 3 real listings reviewed before moving on.
  *(Built in `maps.py`: TCL network from the Grand Lyon WFS, cached a month in
  `data/tcl/`; nearby lines (1.5 km) drawn thick, up to 8 stations labelled; at least
  1.2 km of neighbourhood kept in view; JPEG 1280x960 sent just before the card. A
  failing map never blocks the card. Visual check: Bron 50 m, Villeurbanne 800 m,
  Vénissieux 2 km rendered and reviewed.)*
- [x] 12. **Telegram.** Card formatting (MarkdownV2 escaping), photo + caption + inline
  keyboard (URL button, copy-text button, status buttons), callbacks update the store.
  Only the owner's chat id is accepted.
  *(The message goes in a tap-to-copy code block: Telegram caps copy buttons at 256
  characters, so the button only appears for short messages. The map photo, once step 11
  exists, is sent just before the card rather than as its caption, since captions are
  capped at 1024 characters. `/chatid` replies with the chat id. Real check: a test
  card from the live SeLoger listing was accepted by Telegram.)*
  *Tests:* formatting of complete and degraded cards; escaping of special characters;
  callback from another chat id → ignored.
- [x] 13. **App loop + autostart.** Scan job every 5 min from 07:00 to 23:30, quiet at
  night (listings found at night are sent at 07:00, best first); daily 19:00 heartbeat (owner: 19:00, was 21:00)
  ("47 alerts read, 12 analysed, 3 sent"); alert if no email has been read for 24 h.
  Task Scheduler script.
  *Tests:* quiet-hours queueing; one failing listing doesn't stop the batch.
  *(Built as `pipeline.py` + `schedule.py` + `app.py`, entry point `uv run appart-lyon`.
  The scan runs every 5 min day and night; only sending waits for 07:00-23:30. Work is
  driven from `status='new'` rows with no analysis, so a crash loses nothing; a listing
  failing 3 times is given up. Blocking work runs on one worker thread. The "no email
  for 24 h" alert is part of the 19:00 summary. `scripts/install-autostart.ps1`
  registers the login task; the owner runs it. Live: one scan on the real mailbox.)*
- [ ] 14. **End-to-end dry run** on the real mailbox with notifications sent to the owner,
  for half a day. Fix what shows up, tune the threshold.

## Testing & verification

- `uv run ruff check . && uv run ruff format --check .`, strict type check, `uv run pytest`
  green at every commit, output pasted.
- External services (IMAP, BAN, Google, Telegram) sit behind small interfaces and are
  mocked in tests. HTTP mocked with `respx`.
- Real-world checks, with evidence pasted: extraction regression set (step 6), 3 map
  screenshots (step 11), one real Telegram card screenshot (step 12), the dry-run log
  (step 14).

## Owner actions (can start today, no code needed)

1. Create a dedicated mailbox (Gmail is fine) and an **app password** for IMAP. Put it in
   `.env` yourself; I never handle it.
2. On Leboncoin, SeLoger, Bien'ici, PAP and Logic-Immo: create saved-search alerts sent to
   that mailbox (rental, furnished, ≥ 30 m², ≤ 800 €, Lyon + Villeurbanne + eastern ring;
   "parking" filter where the site has one), with the most frequent sending option.
3. Create a Telegram bot with @BotFather and send it one message (gives the token and your
   chat id).
4. Create a Google Cloud project, enable the Routes API, create a restricted API key
   (billing account required by Google).
5. Keep going on DossierFacile: the shareable link goes into `config.yaml` once validated.

## Risks & open questions

- **Email format unknown until real alerts arrive.** Step 4 is blocked until then; steps
  5–12 don't depend on it and go first if needed.
- **Location precision.** Leboncoin shows an approximate position; the map draws a circle
  and the commute times come from its centre. Shown on the card.
- **Leboncoin may block even low-volume page reads.** Degraded mode keeps the bot useful,
  but parking can then only be read from the email title, so more listings end up
  `unknown` and are excluded. The heartbeat reports how many were excluded that way, so we
  notice if it gets out of hand.
- **Rule-based extraction misses phrasings.** A listing with parking worded oddly is
  excluded silently. Mitigation: the regression set grows with every miss found, and the
  heartbeat lists the count of `unknown`-parking exclusions.
- **Costs.** No LLM. Google Routes: traffic routing is a "Pro" SKU; the free monthly
  allowance must be checked on the pricing page when the key is created, but the grid
  cache keeps volume tiny (tens of calls per day at first, then a few).
- **Rent control, agency fees, scam checks** were in the wish list but are not on the
  critical path: see Out of scope.

## Out of scope (V1.1, right after, if time allows)

- Rent-control check for Lyon/Villeurbanne (reference rents set yearly by prefectoral
  order; needs the official dataset).
- Agency fee cap check, scam heuristics, DPE F warning wording.
- Application tracking beyond the 3 statuses (visits, follow-up reminders after 48 h).
- Daily market digest, price trends.
- Any automatic sending of messages, any scraping of search result pages.
- Any LLM call (extraction or message writing).

## Plan changes

- 2026-11-30 (desktop): Google Routes replaced by free services at the owner's request:
  OSRM for the car (no traffic data, times multiplied by configurable peak/off-peak
  factors) and Transitous for TCL (Navitia's free tier no longer exists). Transitous
  requires the code to be open source: the repository becomes public, MIT license. Daily summary moved to 19:00.

- 2026-11-30: Work address set (in `config.yaml`). Listings with no parking information are excluded
  (owner's decision). Claude dropped at the owner's request: extraction becomes keyword
  rules with the evidence shown on the card, and the message becomes an editable template.
