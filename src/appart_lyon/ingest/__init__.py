"""Alert emails -> stored listings."""

import logging
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import ValidationError

from appart_lyon.ingest.emails import listings_from_email
from appart_lyon.ingest.imap import MailMessage
from appart_lyon.models import MailboxCursor, RawListing
from appart_lyon.store import AddOutcome, Store

logger = logging.getLogger(__name__)


class MailSource(Protocol):
    def new_messages(self, cursor: MailboxCursor | None) -> list[MailMessage]: ...


class UrlResolver(Protocol):
    def resolve(self, url: str) -> str: ...


@dataclass
class IngestReport:
    emails_read: int = 0
    listings_found: int = 0
    already_seen: int = 0
    duplicates: int = 0
    new_ids: list[int] = field(default_factory=list)


def ingest_new_emails(
    mailbox: MailSource, store: Store, resolver: UrlResolver
) -> IngestReport:
    """Read emails received since the last run and store their listings.

    The cursor is saved after each email, so a crash resumes where it stopped.
    """
    report = IngestReport()
    for message in mailbox.new_messages(store.mailbox_cursor()):
        report.emails_read += 1
        for listing in listings_from_email(message.raw):
            report.listings_found += 1
            try:
                resolved = RawListing.model_validate(
                    listing.model_dump() | {"url": resolver.resolve(str(listing.url))}
                )
                result = store.add(resolved)
            except (ValidationError, ValueError) as exc:
                logger.warning("listing from UID %s skipped: %s", message.uid, exc)
                continue
            if result.outcome is AddOutcome.NEW:
                report.new_ids.append(result.listing_id)
            elif result.outcome is AddOutcome.ALREADY_SEEN:
                report.already_seen += 1
            else:
                report.duplicates += 1
        store.save_mailbox_cursor(message.cursor)
    return report
