import logging
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

import pytest

from appart_lyon.ingest import emails
from appart_lyon.ingest.emails import listings_from_email
from appart_lyon.models import RawListing, Site

FIXTURES = Path(__file__).parents[1] / "fixtures" / "emails"
DATE = "Mon, 30 Nov 2026 14:04:27 +0100"
LISTING_HTML = (
    '<a href="https://click.by.seloger.com/?qs=A" name="adtype1_1">Studio meublé</a>'
    '<a href="https://click.by.seloger.com/?qs=B" name="adprice1_1">'
    "640 € charges comprises</a>"
)


def _email(sender: str, html: str = LISTING_HTML, date: str | None = DATE) -> bytes:
    message = EmailMessage()
    message["From"] = sender
    message["Subject"] = "Alerte"
    if date is not None:
        message["Date"] = date
    message.set_content("texte")
    message.add_alternative(html, subtype="html")
    return bytes(message)


def test_real_seloger_alert_is_routed_to_the_seloger_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def record(html: str, received_at: datetime) -> list[RawListing]:
        seen.append(html)
        return []

    monkeypatch.setitem(emails.PARSERS, "seloger.com", record)

    listings_from_email((FIXTURES / "seloger_alert_1.eml").read_bytes())

    assert len(seen) == 1
    assert 'name="adtype1_1"' in seen[0]


def test_listing_from_a_routed_email_is_a_seloger_listing() -> None:
    (listing,) = listings_from_email(_email("annonces@alertes.seloger.com"))

    assert listing.site is Site.SELOGER


def test_received_date_comes_from_the_date_header() -> None:
    (listing,) = listings_from_email(_email('"SeLoger" <annonces@alertes.seloger.com>'))

    assert listing.received_at.isoformat() == "2026-11-30T14:04:27+01:00"


def test_missing_date_header_falls_back_to_an_aware_now() -> None:
    (listing,) = listings_from_email(_email("annonces@alertes.seloger.com", date=None))

    assert listing.received_at.utcoffset() is not None


def test_unknown_sender_is_ignored_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        listings = listings_from_email(_email("noreply@google.com"))

    assert listings == []
    assert "google.com" in caplog.text


def test_lookalike_sender_domain_is_not_trusted() -> None:
    assert listings_from_email(_email("annonces@seloger.com.evil.example")) == []
    assert listings_from_email(_email("annonces@notseloger.com")) == []


@pytest.mark.parametrize(
    "raw",
    [b"", b"\x00\xff garbage", b"From: annonces@alertes.seloger.com\r\n\r\n"],
)
def test_malformed_email_gives_nothing_and_never_raises(raw: bytes) -> None:
    assert listings_from_email(raw) == []


def test_a_parser_crash_is_contained(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(html: str, received_at: datetime) -> list[RawListing]:
        raise RuntimeError("parser bug")

    monkeypatch.setitem(emails.PARSERS, "seloger.com", boom)

    assert listings_from_email(_email("annonces@alertes.seloger.com")) == []
    assert "parser bug" in caplog.text
