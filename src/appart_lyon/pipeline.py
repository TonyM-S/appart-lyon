"""From stored listings to sent cards.

`Scanner.scan` (blocking: IMAP, browser, HTTP) reads new alerts and analyses every
listing still `new` with no analysis, so a crash anywhere just means the next scan
picks the work up again. `send_pending` (async) sends the analysed listings worth
it, best score first; the app calls it only during active hours, so listings found
at night wait for the morning.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from telegram import InlineKeyboardMarkup

from appart_lyon.config import AppConfig
from appart_lyon.enrich.extract import extract_details
from appart_lyon.enrich.page import FetchStatus, PageResult
from appart_lyon.ingest import IngestReport
from appart_lyon.message import render_message
from appart_lyon.models import (
    Analysis,
    Commute,
    GeoPoint,
    ListingDetails,
    ListingStatus,
    LocationHint,
    Site,
)
from appart_lyon.notify.card import CardData, build_keyboard, format_card
from appart_lyon.scoring import (
    RejectReason,
    Score,
    ScoreComponent,
    reject_reasons,
    score_listing,
    should_notify,
    with_alert_parking,
)
from appart_lyon.store import Store, StoredListing

__all__ = ["Analysis", "ScanReport", "Scanner", "analyse", "send_pending"]

MAX_ATTEMPTS = 3

logger = logging.getLogger(__name__)


class Fetcher(Protocol):
    def fetch(self, url: str, site: Site) -> PageResult: ...


class Locator(Protocol):
    def locate(
        self, hint: LocationHint | None, city: str | None
    ) -> GeoPoint | None: ...


class CommuteSource(Protocol):
    def compute(self, point: GeoPoint) -> Commute: ...


class CardSender(Protocol):
    async def send_card(
        self, text: str, keyboard: InlineKeyboardMarkup, photo: bytes | None
    ) -> None: ...


def analyse(
    stored: StoredListing,
    config: AppConfig,
    fetcher: Fetcher,
    geocoder: Locator,
    commute_source: CommuteSource,
) -> Analysis:
    raw = stored.listing
    page = fetcher.fetch(str(raw.url), raw.site)
    verified = page.status is FetchStatus.FETCHED
    details = extract_details(raw.title, page.text or "")
    if page.status is FetchStatus.GONE:
        return Analysis(details=details, verified=False, reasons=["gone"])
    details = with_alert_parking(details, raw.site, config.criteria)

    reasons = [reason.value for reason in reject_reasons(raw, details, config.criteria)]
    if reasons:
        return Analysis(details=details, verified=verified, reasons=reasons)

    position = geocoder.locate(details.location_hint, raw.city)
    commute = commute_source.compute(position) if position is not None else None
    score = score_listing(raw, details, commute, config)
    notify = should_notify(score.total, config.scoring)
    return Analysis(
        details=details,
        verified=verified,
        reasons=[] if notify else ["low_score"],
        notify=notify,
        score_total=score.total,
        missing=[component.value for component in score.missing],
        commute=commute,
        position=position,
        message=render_message(raw, details, config.message),
    )


@dataclass
class ScanReport:
    emails_read: int = 0
    ingest_failed: bool = False
    analysed: int = 0
    to_notify: int = 0
    errors: int = 0


class Scanner:
    """Owns the blocking work. Keep each instance on one thread (sqlite, browser)."""

    def __init__(
        self,
        store: Store,
        config: AppConfig,
        ingest: Callable[[Store], IngestReport],
        fetcher: Fetcher,
        geocoder: Locator,
        commute: CommuteSource,
        mapper: Callable[[int, Analysis], Path | None] | None = None,
    ) -> None:
        self._store = store
        self._config = config
        self._ingest = ingest
        self._fetcher = fetcher
        self._geocoder = geocoder
        self._commute = commute
        self._mapper = mapper

    def scan(self, now: datetime) -> ScanReport:
        report = ScanReport()
        day = now.date()
        try:
            ingested = self._ingest(self._store)
            report.emails_read = ingested.emails_read
            self._store.bump(day, "emails_read", ingested.emails_read)
            if ingested.emails_read:
                self._store.set_last_email_at(now)
        except Exception:
            logger.exception("reading the mailbox failed; analysing stored listings")
            report.ingest_failed = True

        for stored in self._store.new_unanalysed():
            try:
                analysis = analyse(
                    stored, self._config, self._fetcher, self._geocoder, self._commute
                )
            except Exception:
                logger.exception("analysis of listing %s failed", stored.id)
                report.errors += 1
                self._store.bump(day, "errors")
                if self._store.record_failure(stored.id) >= MAX_ATTEMPTS:
                    self._give_up(stored.id)
                continue
            if analysis.notify:
                analysis = self._with_map(stored.id, analysis)
            self._store.save_analysis(stored.id, analysis)
            if not analysis.notify:
                self._store.set_status(stored.id, ListingStatus.FILTERED)
            report.analysed += 1
            report.to_notify += int(analysis.notify)
            self._store.bump(day, "analysed")
            if RejectReason.PARKING_UNKNOWN.value in analysis.reasons:
                self._store.bump(day, "parking_unknown")
        return report

    def _with_map(self, listing_id: int, analysis: Analysis) -> Analysis:
        if self._mapper is None:
            return analysis
        try:
            path = self._mapper(listing_id, analysis)
        except Exception:
            logger.exception(
                "map of listing %s failed; card goes without it", listing_id
            )
            return analysis
        if path is None:
            return analysis
        return analysis.model_copy(update={"map_path": str(path)})

    def _give_up(self, listing_id: int) -> None:
        logger.error("listing %s failed %s times, given up", listing_id, MAX_ATTEMPTS)
        self._store.save_analysis(
            listing_id,
            Analysis(details=ListingDetails(), verified=False, reasons=["error"]),
        )
        self._store.set_status(listing_id, ListingStatus.FILTERED)


async def send_pending(
    store: Store, notifier: CardSender, config: AppConfig, now: datetime
) -> int:
    """Send every waiting card, best first. Stops at the first failure."""
    sent = 0
    for stored, analysis in store.pending_notifications():
        card = CardData(
            listing_id=stored.id,
            raw=stored.listing,
            details=analysis.details,
            score=Score(
                total=analysis.score_total or 0,
                components={},
                missing=tuple(ScoreComponent(name) for name in analysis.missing),
            ),
            commute=analysis.commute,
            position=analysis.position,
            message=analysis.message or "",
            details_verified=analysis.verified,
            work_name=config.places.work.name,
            centre_name=config.places.centre.name,
        )
        try:
            await notifier.send_card(
                format_card(card, now),
                build_keyboard(stored.id, str(stored.listing.url), card.message),
                photo=_read_map(analysis.map_path),
            )
        except Exception:
            logger.exception("sending listing %s failed; retry next time", stored.id)
            break
        store.set_status(stored.id, ListingStatus.NOTIFIED)
        store.bump(now.date(), "sent")
        sent += 1
    return sent


def _read_map(path: str | None) -> bytes | None:
    if path is None:
        return None
    try:
        return Path(path).read_bytes()
    except OSError:
        logger.warning("map %s missing; card goes without it", path)
        return None
