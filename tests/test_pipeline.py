import asyncio
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from telegram import InlineKeyboardMarkup

from appart_lyon.config import AppConfig, load_config
from appart_lyon.enrich.page import FetchStatus, PageResult
from appart_lyon.ingest import IngestReport
from appart_lyon.models import (
    Commute,
    GeoPoint,
    ListingStatus,
    LocationHint,
    RawListing,
    Site,
)
from appart_lyon.pipeline import Analysis, Scanner, analyse, send_pending
from appart_lyon.store import Store

PARIS = ZoneInfo("Europe/Paris")
NIGHT = datetime(2026, 12, 2, 2, 0, tzinfo=PARIS)
MORNING = datetime(2026, 12, 2, 7, 0, tzinfo=PARIS)
CONFIG: AppConfig = load_config(Path(__file__).parents[1] / "config.example.yaml")

GOOD_TEXT = (
    "Studio meublé de 40 m², 600 € charges comprises, place de parking en sous-sol, "
    "DPE C, 2e étage avec ascenseur, balcon."
)


class FakeFetcher:
    def __init__(self, results: dict[str, PageResult | Exception]) -> None:
        self.results = results

    def fetch(self, url: str, site: Site) -> PageResult:
        result = self.results.get(url, PageResult(FetchStatus.SKIPPED))
        if isinstance(result, Exception):
            raise result
        return result


class FakeGeocoder:
    def locate(self, hint: LocationHint | None, city: str | None) -> GeoPoint | None:
        return GeoPoint(lat=45.74, lon=4.91, radius_m=800, label=city or "?")


class FakeCommute:
    def compute(self, point: GeoPoint) -> Commute:
        return Commute(
            car_to_work_peak_min=15, transit_to_centre_min=20, transit_to_work_min=35
        )


def _raw(n: int, *, site: Site = Site.PAP, title: str = "Studio meublé") -> RawListing:
    return RawListing(
        site=site,
        url=f"https://www.pap.fr/annonce/{n}",
        title=title,
        rent_cc=600 + n,
        surface_m2=40,
        city="Bron",
        received_at=NIGHT - timedelta(minutes=n),
    )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "listings.db") as opened:
        yield opened


def _scanner(store: Store, fetcher: FakeFetcher, emails: int = 0) -> Scanner:
    return Scanner(
        store=store,
        config=CONFIG,
        ingest=lambda _: IngestReport(emails_read=emails),
        fetcher=fetcher,
        geocoder=FakeGeocoder(),
        commute=FakeCommute(),
    )


# --- Analysis of one listing -------------------------------------------------------


def test_good_listing_with_parking_in_its_page_is_to_notify(store: Store) -> None:
    store.add(_raw(1))
    stored = store.get(1)
    fetcher = FakeFetcher(
        {str(stored.listing.url): PageResult(FetchStatus.FETCHED, GOOD_TEXT)}
    )

    analysis = analyse(stored, CONFIG, fetcher, FakeGeocoder(), FakeCommute())

    assert analysis.notify is True
    assert analysis.verified is True
    assert analysis.reasons == []
    assert analysis.score_total is not None and analysis.score_total >= 60
    assert analysis.message and "Bonjour" in analysis.message


def test_page_not_read_and_no_parking_word_is_filtered_as_parking_unknown(
    store: Store,
) -> None:
    store.add(_raw(1))

    analysis = analyse(
        store.get(1), CONFIG, FakeFetcher({}), FakeGeocoder(), FakeCommute()
    )

    assert analysis.notify is False
    assert analysis.verified is False
    assert analysis.reasons == ["parking_unknown"]


def test_seloger_listing_relies_on_the_alert_parking_filter(store: Store) -> None:
    store.add(_raw(1, site=Site.SELOGER, title="Studio meublé 40 m²"))

    analysis = analyse(
        store.get(1), CONFIG, FakeFetcher({}), FakeGeocoder(), FakeCommute()
    )

    assert analysis.reasons == []
    assert analysis.details.parking_evidence is not None
    assert "filtre de l'alerte" in analysis.details.parking_evidence


def test_removed_listing_is_filtered_as_gone(store: Store) -> None:
    store.add(_raw(1))
    fetcher = FakeFetcher(
        {"https://www.pap.fr/annonce/1": PageResult(FetchStatus.GONE)}
    )

    analysis = analyse(store.get(1), CONFIG, fetcher, FakeGeocoder(), FakeCommute())

    assert analysis.reasons == ["gone"]


def test_analysis_round_trips_through_the_store(store: Store) -> None:
    store.add(_raw(1))
    fetcher = FakeFetcher(
        {"https://www.pap.fr/annonce/1": PageResult(FetchStatus.FETCHED, GOOD_TEXT)}
    )
    analysis = analyse(store.get(1), CONFIG, fetcher, FakeGeocoder(), FakeCommute())

    store.save_analysis(1, analysis)

    assert store.pending_notifications()[0][1] == analysis


# --- Scan ----------------------------------------------------------------------------


def test_scan_analyses_new_listings_and_filters_the_rejected(store: Store) -> None:
    store.add(_raw(1))
    store.add(_raw(2))
    fetcher = FakeFetcher(
        {"https://www.pap.fr/annonce/1": PageResult(FetchStatus.FETCHED, GOOD_TEXT)}
    )

    report = _scanner(store, fetcher, emails=3).scan(NIGHT)

    assert (report.emails_read, report.analysed, report.to_notify) == (3, 2, 1)
    assert store.get(2).status is ListingStatus.FILTERED
    assert store.get(1).status is ListingStatus.NEW
    counts = store.daily_counts(NIGHT.date())
    assert counts["emails_read"] == 3
    assert counts["analysed"] == 2
    assert counts["parking_unknown"] == 1


def test_a_listing_is_analysed_only_once(store: Store) -> None:
    store.add(_raw(1))
    scanner = _scanner(store, FakeFetcher({}))

    scanner.scan(NIGHT)

    assert scanner.scan(NIGHT).analysed == 0


def test_one_failing_listing_does_not_stop_the_batch(store: Store) -> None:
    store.add(_raw(1))
    store.add(_raw(2))
    fetcher = FakeFetcher(
        {
            "https://www.pap.fr/annonce/1": RuntimeError("boom"),
            "https://www.pap.fr/annonce/2": PageResult(FetchStatus.FETCHED, GOOD_TEXT),
        }
    )

    report = _scanner(store, fetcher).scan(NIGHT)

    assert (report.analysed, report.errors) == (1, 1)
    assert store.get(1).status is ListingStatus.NEW


def test_a_listing_failing_three_times_is_given_up(store: Store) -> None:
    store.add(_raw(1))
    scanner = _scanner(
        store, FakeFetcher({"https://www.pap.fr/annonce/1": RuntimeError("boom")})
    )

    for _ in range(3):
        scanner.scan(NIGHT)

    assert store.get(1).status is ListingStatus.FILTERED
    assert scanner.scan(NIGHT).errors == 0


def test_mailbox_failure_still_analyses_stored_listings(store: Store) -> None:
    store.add(_raw(1))

    def broken(_: Store) -> IngestReport:
        raise ConnectionError("imap down")

    scanner = Scanner(
        store=store,
        config=CONFIG,
        ingest=broken,
        fetcher=FakeFetcher({}),
        geocoder=FakeGeocoder(),
        commute=FakeCommute(),
    )

    report = scanner.scan(NIGHT)

    assert report.ingest_failed is True
    assert report.analysed == 1


def test_last_email_time_is_recorded_only_when_emails_were_read(store: Store) -> None:
    _scanner(store, FakeFetcher({}), emails=0).scan(NIGHT)
    assert store.last_email_at() is None

    _scanner(store, FakeFetcher({}), emails=2).scan(NIGHT)
    assert store.last_email_at() == NIGHT


# --- Sending ---------------------------------------------------------------------


class FakeNotifier:
    def __init__(self, fail_after: int | None = None) -> None:
        self.cards: list[str] = []
        self.fail_after = fail_after

    async def send_card(
        self, text: str, keyboard: InlineKeyboardMarkup, photo: bytes | None
    ) -> None:
        if self.fail_after is not None and len(self.cards) >= self.fail_after:
            raise RuntimeError("telegram down")
        self.cards.append(text)


def _analysed_night_listings(store: Store) -> None:
    for n in (1, 2):
        store.add(_raw(n))
    fetcher = FakeFetcher(
        {
            "https://www.pap.fr/annonce/1": PageResult(
                FetchStatus.FETCHED, GOOD_TEXT.replace("600 €", "760 €")
            ),
            "https://www.pap.fr/annonce/2": PageResult(FetchStatus.FETCHED, GOOD_TEXT),
        }
    )
    _scanner(store, fetcher).scan(NIGHT)


def test_night_listings_wait_then_go_out_in_the_morning(store: Store) -> None:
    _analysed_night_listings(store)
    assert len(store.pending_notifications()) == 2  # nothing sent by the night scan
    notifier = FakeNotifier()

    sent = asyncio.run(send_pending(store, notifier, CONFIG, MORNING))

    assert sent == 2
    assert notifier.cards[0].startswith("🏠 *")
    assert store.pending_notifications() == []
    assert store.get(1).status is ListingStatus.NOTIFIED
    assert store.daily_counts(MORNING.date())["sent"] == 2


def test_best_score_is_sent_first(store: Store) -> None:
    _analysed_night_listings(store)
    pending = store.pending_notifications()

    assert [s.id for s, _ in pending] == [2, 1]
    scores = [a.score_total or 0 for _, a in pending]
    assert scores[0] > scores[1]


def test_telegram_failure_keeps_the_rest_for_next_time(store: Store) -> None:
    _analysed_night_listings(store)

    sent = asyncio.run(send_pending(store, FakeNotifier(fail_after=1), CONFIG, MORNING))

    assert sent == 1
    assert [s.id for s, _ in store.pending_notifications()] == [1]


def test_analysis_is_a_plain_model() -> None:
    assert Analysis.model_fields.keys() >= {
        "details",
        "notify",
        "reasons",
        "score_total",
    }


# --- Map image --------------------------------------------------------------


def _scanner_with_map(
    store: Store, mapper: Callable[[int, Analysis], Path | None]
) -> Scanner:
    return Scanner(
        store=store,
        config=CONFIG,
        ingest=lambda _: IngestReport(),
        fetcher=FakeFetcher(
            {"https://www.pap.fr/annonce/1": PageResult(FetchStatus.FETCHED, GOOD_TEXT)}
        ),
        geocoder=FakeGeocoder(),
        commute=FakeCommute(),
        mapper=mapper,
    )


def test_a_listing_to_send_gets_its_map(store: Store, tmp_path: Path) -> None:
    store.add(_raw(1))
    image = tmp_path / "1.jpg"

    def mapper(stored: object, analysis: Analysis) -> Path:
        image.write_bytes(b"JPEG")
        return image

    _scanner_with_map(store, mapper).scan(NIGHT)

    ((_, analysis),) = store.pending_notifications()
    assert analysis.map_path == str(image)


def test_a_failing_map_does_not_lose_the_listing(store: Store) -> None:
    store.add(_raw(1))

    def mapper(stored: object, analysis: Analysis) -> Path:
        raise RuntimeError("no WebGL")

    report = _scanner_with_map(store, mapper).scan(NIGHT)

    ((_, analysis),) = store.pending_notifications()
    assert analysis.map_path is None
    assert report.errors == 0


class PhotoNotifier(FakeNotifier):
    def __init__(self) -> None:
        super().__init__()
        self.photos: list[bytes | None] = []

    async def send_card(
        self, text: str, keyboard: InlineKeyboardMarkup, photo: bytes | None
    ) -> None:
        self.photos.append(photo)
        await super().send_card(text, keyboard, photo)


def test_the_map_is_sent_with_the_card(store: Store, tmp_path: Path) -> None:
    store.add(_raw(1))
    image = tmp_path / "1.jpg"
    image.write_bytes(b"JPEG")
    _scanner_with_map(store, lambda stored, analysis: image).scan(NIGHT)
    notifier = PhotoNotifier()

    asyncio.run(send_pending(store, notifier, CONFIG, MORNING))

    assert notifier.photos == [b"JPEG"]


def test_a_missing_map_file_sends_the_card_alone(store: Store, tmp_path: Path) -> None:
    store.add(_raw(1))
    _scanner_with_map(store, lambda stored, analysis: tmp_path / "gone.jpg").scan(NIGHT)
    notifier = PhotoNotifier()

    asyncio.run(send_pending(store, notifier, CONFIG, MORNING))

    assert notifier.photos == [None]
