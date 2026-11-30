from collections.abc import Iterator
from email.message import EmailMessage
from pathlib import Path

import pytest

from appart_lyon.ingest import ingest_new_emails
from appart_lyon.ingest.imap import MailboxCursor, MailMessage
from appart_lyon.models import ListingStatus
from appart_lyon.store import Store

REAL_URL = "https://www.seloger.com/annonce/location/villeurbanne-69100/AAA"


def _alert(token: str, rent: int) -> bytes:
    message = EmailMessage()
    message["From"] = "annonces@alertes.seloger.com"
    message["Date"] = "Mon, 30 Nov 2026 14:04:27 +0100"
    message.set_content("texte")
    message.add_alternative(
        f'<a href="https://click.by.seloger.com/?qs={token}" name="adtype1_1">'
        "Studio</a>"
        f'<a href="https://click.by.seloger.com/?qs={token}p" name="adprice1_1">'
        f"{rent} € charges comprises</a>",
        subtype="html",
    )
    return bytes(message)


class FakeMailbox:
    def __init__(self, raws: list[bytes]) -> None:
        self.raws = raws
        self.asked_with: list[MailboxCursor | None] = []

    def new_messages(self, cursor: MailboxCursor | None) -> list[MailMessage]:
        self.asked_with.append(cursor)
        start = 0 if cursor is None else cursor.last_uid
        return [
            MailMessage(uid=uid, raw=raw, cursor=MailboxCursor(1, uid))
            for uid, raw in enumerate(self.raws, start=1)
            if uid > start
        ]


class FakeResolver:
    def __init__(self, mapping: dict[str, str]) -> None:
        self.mapping = mapping

    def resolve(self, url: str) -> str:
        return self.mapping.get(url, url)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "listings.db") as opened:
        yield opened


def test_new_listings_are_stored_with_their_resolved_url(store: Store) -> None:
    resolver = FakeResolver({"https://click.by.seloger.com/?qs=T1": REAL_URL})

    report = ingest_new_emails(FakeMailbox([_alert("T1", 640)]), store, resolver)

    assert (report.emails_read, report.listings_found, report.new_ids) == (1, 1, [1])
    stored = store.get(1)
    assert str(stored.listing.url) == REAL_URL
    assert stored.status is ListingStatus.NEW


def test_cursor_is_saved_so_the_next_run_skips_read_emails(store: Store) -> None:
    mailbox = FakeMailbox([_alert("T1", 640), _alert("T2", 700)])
    ingest_new_emails(mailbox, store, FakeResolver({}))

    report = ingest_new_emails(mailbox, store, FakeResolver({}))

    assert store.mailbox_cursor() == MailboxCursor(1, 2)
    assert mailbox.asked_with[-1] == MailboxCursor(1, 2)
    assert report.emails_read == 0


def test_same_listing_in_two_emails_is_stored_once(store: Store) -> None:
    resolver = FakeResolver(
        {
            "https://click.by.seloger.com/?qs=T1": REAL_URL,
            "https://click.by.seloger.com/?qs=T2": REAL_URL + "?utm_source=x",
        }
    )

    report = ingest_new_emails(
        FakeMailbox([_alert("T1", 640), _alert("T2", 640)]), store, resolver
    )

    assert report.new_ids == [1]
    assert report.already_seen == 1
    assert store.count() == 1


def test_a_bad_email_does_not_stop_the_batch(store: Store) -> None:
    report = ingest_new_emails(
        FakeMailbox([b"\x00garbage", _alert("T2", 700)]), store, FakeResolver({})
    )

    assert report.emails_read == 2
    assert report.new_ids == [1]
