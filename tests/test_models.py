from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from appart_lyon.models import RawListing, Site

RECEIVED = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)


def _listing(**overrides: object) -> RawListing:
    fields: dict[str, object] = {
        "site": "leboncoin",
        "url": "https://www.leboncoin.fr/ad/locations/123",
        "title": "Studio meublé 32 m²",
        "rent_cc": 690,
        "surface_m2": 32,
        "city": "Bron",
        "received_at": RECEIVED,
    }
    fields.update(overrides)
    return RawListing.model_validate(fields)


def test_valid_listing_parses_site_enum() -> None:
    listing = _listing()

    assert listing.site is Site.LEBONCOIN
    assert listing.rent_cc == 690


def test_optional_fields_may_be_missing() -> None:
    listing = _listing(rent_cc=None, surface_m2=None, city=None)

    assert listing.rent_cc is None
    assert listing.surface_m2 is None
    assert listing.city is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rent_cc", -1),
        ("surface_m2", 0),
        ("url", "ftp://example.com/ad"),
        ("title", ""),
        ("site", "unknown-site"),
        ("received_at", datetime(2026, 12, 1, 9, 30)),
    ],
)
def test_invalid_values_are_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _listing(**{field: value})
