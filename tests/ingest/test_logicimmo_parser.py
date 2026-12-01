import email
from datetime import UTC, datetime
from pathlib import Path

from appart_lyon.ingest.emails import listings_from_email
from appart_lyon.ingest.parsers.seloger import parse_logicimmo
from appart_lyon.models import TRACKER_HOSTS, Site

FIXTURES = Path(__file__).parents[1] / "fixtures" / "emails"
RECEIVED = datetime(2026, 12, 1, 15, 35, tzinfo=UTC)


def _fixture_bytes() -> bytes:
    return (FIXTURES / "logicimmo_alert_1.eml").read_bytes()


def _fixture_html() -> str:
    message = email.message_from_bytes(_fixture_bytes())
    for part in message.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            assert isinstance(payload, bytes)
            return payload.decode("utf-8")
    raise AssertionError("fixture has no HTML part")


def test_real_logicimmo_alert_fields_are_read() -> None:
    (listing,) = parse_logicimmo(_fixture_html(), RECEIVED)

    assert listing.site is Site.LOGICIMMO
    assert listing.title == "Appartement"
    assert listing.rent_cc == 775
    assert listing.surface_m2 == 39
    assert listing.city == "Lyon 3ème arrondissement"
    assert listing.url.host == "click.by.logic-immo.com"


def test_logicimmo_alert_email_is_routed_to_its_parser() -> None:
    (listing,) = listings_from_email(_fixture_bytes())

    assert listing.site is Site.LOGICIMMO


def test_logicimmo_click_tracker_is_a_known_tracker() -> None:
    assert "click.by.logic-immo.com" in TRACKER_HOSTS
