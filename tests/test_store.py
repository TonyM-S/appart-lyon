from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from appart_lyon.ingest.imap import MailboxCursor
from appart_lyon.models import ListingStatus, RawListing, Site
from appart_lyon.store import (
    AddOutcome,
    InvalidTransitionError,
    ListingNotFoundError,
    Store,
    city_key,
    normalize_url,
)

NOW = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)


def _listing(**overrides: object) -> RawListing:
    fields: dict[str, object] = {
        "site": "leboncoin",
        "url": "https://www.leboncoin.fr/ad/locations/123",
        "title": "Studio meublé 32 m²",
        "rent_cc": 690,
        "surface_m2": 32,
        "city": "Bron",
        "received_at": NOW,
    }
    fields.update(overrides)
    return RawListing.model_validate(fields)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "listings.db") as opened:
        yield opened


# --- URL and city normalisation -------------------------------------------


@pytest.mark.parametrize(
    "variant",
    [
        "https://www.leboncoin.fr/ad/locations/123",
        "https://WWW.LEBONCOIN.FR/ad/locations/123",
        "https://www.leboncoin.fr/ad/locations/123/",
        "https://www.leboncoin.fr/ad/locations/123#photos",
        "https://www.leboncoin.fr/ad/locations/123?utm_source=alert&utm_medium=email",
        "https://www.leboncoin.fr/ad/locations/123?xtor=EPR-1&at_medium=email",
        "http://www.leboncoin.fr/ad/locations/123",
    ],
)
def test_url_variants_normalise_to_the_same_key(variant: str) -> None:
    assert normalize_url(variant) == normalize_url(
        "https://www.leboncoin.fr/ad/locations/123"
    )


def test_meaningful_query_parameters_are_kept() -> None:
    assert normalize_url("https://example.fr/annonce?id=1") != normalize_url(
        "https://example.fr/annonce?id=2"
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Vénissieux", "venissieux"),
        ("  Saint-Priest ", "saint-priest"),
        ("LYON  3E", "lyon 3e"),
    ],
)
def test_city_key(raw: str, expected: str) -> None:
    assert city_key(raw) == expected


# --- Adding listings ------------------------------------------------------


def test_first_listing_is_new(store: Store) -> None:
    result = store.add(_listing())

    assert result.outcome is AddOutcome.NEW
    assert result.duplicate_of is None
    assert store.get(result.listing_id).status is ListingStatus.NEW


def test_same_url_twice_is_stored_once(store: Store) -> None:
    first = store.add(_listing())
    second = store.add(
        _listing(url="https://www.leboncoin.fr/ad/locations/123?utm_source=mail")
    )

    assert second.outcome is AddOutcome.ALREADY_SEEN
    assert second.listing_id == first.listing_id
    assert store.count() == 1


def test_same_flat_on_another_site_is_a_duplicate(store: Store) -> None:
    original = store.add(_listing())
    copy = store.add(
        _listing(
            site=Site.SELOGER,
            url="https://www.seloger.com/annonces/locations/bron/456.htm",
            title="Appartement 1 pièce 32 m²",
            rent_cc=695,
            surface_m2=32.5,
            city="BRON",
            received_at=NOW + timedelta(hours=3),
        )
    )

    assert copy.outcome is AddOutcome.DUPLICATE
    assert copy.duplicate_of == original.listing_id
    stored = store.get(copy.listing_id)
    assert stored.status is ListingStatus.DUPLICATE
    assert stored.duplicate_of == original.listing_id


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"rent_cc": 720}, id="rent differs by more than 10 euros"),
        pytest.param({"surface_m2": 34}, id="surface differs by more than 1 m2"),
        pytest.param({"city": "Chassieu"}, id="other city"),
        pytest.param(
            {"received_at": NOW + timedelta(days=15)}, id="more than 14 days apart"
        ),
        pytest.param({"site": Site.LEBONCOIN}, id="same site, other URL"),
    ],
)
def test_similar_but_distinct_listings_are_new(
    store: Store, overrides: dict[str, object]
) -> None:
    store.add(_listing())
    fields: dict[str, object] = {
        "site": Site.SELOGER,
        "url": "https://www.seloger.com/annonces/locations/bron/456.htm",
    }
    fields.update(overrides)

    result = store.add(_listing(**fields))

    assert result.outcome is AddOutcome.NEW


@pytest.mark.parametrize("missing", ["rent_cc", "surface_m2", "city"])
def test_no_fingerprint_dedup_without_rent_surface_and_city(
    store: Store, missing: str
) -> None:
    store.add(_listing())

    result = store.add(
        _listing(
            site=Site.PAP,
            url="https://www.pap.fr/annonces/r789",
            **{missing: None},
        )
    )

    assert result.outcome is AddOutcome.NEW


# --- Status transitions ---------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        [ListingStatus.FILTERED],
        [ListingStatus.NOTIFIED],
        [ListingStatus.NOTIFIED, ListingStatus.CONTACTED],
        [ListingStatus.NOTIFIED, ListingStatus.DISMISSED],
        [ListingStatus.NOTIFIED, ListingStatus.CONTACTED, ListingStatus.DISMISSED],
    ],
)
def test_allowed_status_transitions(store: Store, path: list[ListingStatus]) -> None:
    listing_id = store.add(_listing()).listing_id

    for status in path:
        store.set_status(listing_id, status)

    assert store.get(listing_id).status is path[-1]


@pytest.mark.parametrize(
    "path",
    [
        [ListingStatus.CONTACTED],
        [ListingStatus.FILTERED, ListingStatus.NOTIFIED],
        [ListingStatus.NOTIFIED, ListingStatus.NEW],
        [ListingStatus.NOTIFIED, ListingStatus.DUPLICATE],
    ],
)
def test_forbidden_status_transitions(store: Store, path: list[ListingStatus]) -> None:
    listing_id = store.add(_listing()).listing_id
    *allowed, forbidden = path
    for status in allowed:
        store.set_status(listing_id, status)

    with pytest.raises(InvalidTransitionError):
        store.set_status(listing_id, forbidden)


def test_unknown_listing_raises(store: Store) -> None:
    with pytest.raises(ListingNotFoundError):
        store.get(999)
    with pytest.raises(ListingNotFoundError):
        store.set_status(999, ListingStatus.NOTIFIED)


# --- Persistence ----------------------------------------------------------


def test_data_survives_reopening(tmp_path: Path) -> None:
    path = tmp_path / "listings.db"
    with Store(path) as first:
        listing_id = first.add(_listing()).listing_id
        first.set_status(listing_id, ListingStatus.NOTIFIED)

    with Store(path) as second:
        stored = second.get(listing_id)

    assert stored.status is ListingStatus.NOTIFIED
    assert stored.listing == _listing()


# --- Mailbox cursor --------------------------------------------------------


def test_mailbox_cursor_starts_empty(store: Store) -> None:
    assert store.mailbox_cursor() is None


def test_mailbox_cursor_round_trips_and_is_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "cursor.db"
    with Store(path) as first:
        first.save_mailbox_cursor(MailboxCursor(uidvalidity=7, last_uid=3))
        first.save_mailbox_cursor(MailboxCursor(uidvalidity=7, last_uid=12))
    with Store(path) as reopened:
        assert reopened.mailbox_cursor() == MailboxCursor(uidvalidity=7, last_uid=12)


# --- Tracker links (unresolved click-tracking URLs) ------------------------


def test_same_site_listing_stored_under_a_tracker_link_is_a_duplicate(
    store: Store,
) -> None:
    store.add(_listing(site="seloger", url="https://click.by.seloger.com/?qs=TOKEN1"))

    result = store.add(
        _listing(site="seloger", url="https://www.seloger.com/annonce/location/AAA")
    )

    assert result.outcome is AddOutcome.DUPLICATE


def test_new_tracker_link_matching_a_same_site_listing_is_a_duplicate(
    store: Store,
) -> None:
    store.add(_listing(site="seloger", url="https://www.seloger.com/annonce/AAA"))

    result = store.add(
        _listing(site="seloger", url="https://click.by.seloger.com/?qs=TOKEN2")
    )

    assert result.outcome is AddOutcome.DUPLICATE


def test_two_real_same_site_links_with_the_same_fingerprint_stay_distinct(
    store: Store,
) -> None:
    store.add(_listing(site="seloger", url="https://www.seloger.com/annonce/AAA"))

    result = store.add(
        _listing(site="seloger", url="https://www.seloger.com/annonce/BBB")
    )

    assert result.outcome is AddOutcome.NEW
