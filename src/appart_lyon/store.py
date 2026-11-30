"""SQLite persistence: listings, cross-site deduplication and status tracking."""

import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Self
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from appart_lyon.models import (
    TRACKER_HOSTS,
    Analysis,
    ListingStatus,
    MailboxCursor,
    RawListing,
)

# A listing seen on another site with the same city, a rent within this many
# euros, a surface within this many square metres and received within this
# window is treated as the same flat.
DUPLICATE_RENT_TOLERANCE_EUR = 10
DUPLICATE_SURFACE_TOLERANCE_M2 = 1.0
DUPLICATE_WINDOW = timedelta(days=14)

_TRACKING_PARAM_PREFIXES = ("utm_", "at_")
_TRACKING_PARAMS = frozenset({"xtor"})

_ALLOWED_TRANSITIONS: dict[ListingStatus, frozenset[ListingStatus]] = {
    ListingStatus.NEW: frozenset({ListingStatus.FILTERED, ListingStatus.NOTIFIED}),
    ListingStatus.NOTIFIED: frozenset(
        {ListingStatus.CONTACTED, ListingStatus.DISMISSED}
    ),
    ListingStatus.CONTACTED: frozenset({ListingStatus.DISMISSED}),
}

_MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE listings (
        id INTEGER PRIMARY KEY,
        url_key TEXT NOT NULL UNIQUE,
        site TEXT NOT NULL,
        url TEXT NOT NULL,
        title TEXT NOT NULL,
        rent_cc INTEGER,
        surface_m2 REAL,
        city TEXT,
        city_key TEXT,
        received_at TEXT NOT NULL,
        received_ts REAL NOT NULL,
        status TEXT NOT NULL,
        duplicate_of INTEGER REFERENCES listings (id)
    );
    CREATE INDEX listings_fingerprint ON listings (city_key, rent_cc);
    """,
    """
    CREATE TABLE mailbox_state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        uidvalidity INTEGER NOT NULL,
        last_uid INTEGER NOT NULL
    );
    """,
    """
    CREATE TABLE commute_cache (
        cell_lat INTEGER NOT NULL,
        cell_lon INTEGER NOT NULL,
        leg TEXT NOT NULL,
        minutes REAL NOT NULL,
        computed_at TEXT NOT NULL,
        PRIMARY KEY (cell_lat, cell_lon, leg)
    );
    """,
    """
    CREATE TABLE analyses (
        listing_id INTEGER PRIMARY KEY REFERENCES listings (id),
        notify INTEGER NOT NULL,
        score INTEGER,
        data TEXT NOT NULL,
        analysed_at TEXT NOT NULL
    );
    CREATE TABLE analysis_failures (
        listing_id INTEGER PRIMARY KEY REFERENCES listings (id),
        attempts INTEGER NOT NULL
    );
    CREATE TABLE daily_counts (
        day TEXT NOT NULL,
        name TEXT NOT NULL,
        value INTEGER NOT NULL,
        PRIMARY KEY (day, name)
    );
    CREATE TABLE meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
)


class ListingNotFoundError(LookupError):
    """No listing with this id."""


class InvalidTransitionError(ValueError):
    """The requested status change is not allowed from the current status."""


class AddOutcome(StrEnum):
    NEW = "new"
    ALREADY_SEEN = "already_seen"
    DUPLICATE = "duplicate"


@dataclass(frozen=True, slots=True)
class AddResult:
    outcome: AddOutcome
    listing_id: int
    duplicate_of: int | None = None


@dataclass(frozen=True, slots=True)
class StoredListing:
    id: int
    listing: RawListing
    status: ListingStatus
    duplicate_of: int | None


def normalize_url(url: str) -> str:
    """Canonical form of a listing URL, used to recognise the same ad twice.

    Drops the fragment and tracking parameters, ignores scheme, host case and a
    trailing slash. Other query parameters are kept, sorted.
    """
    parts = urlsplit(url.strip())
    query = sorted(
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key not in _TRACKING_PARAMS and not key.startswith(_TRACKING_PARAM_PREFIXES)
    )
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(("https", parts.netloc.lower(), path, urlencode(query), ""))


def city_key(city: str) -> str:
    """Lowercase, accent-free, whitespace-collapsed city name."""
    decomposed = unicodedata.normalize("NFKD", city)
    ascii_only = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(ascii_only.lower().split())


class Store:
    """Listing database. Use as a context manager so the connection is closed."""

    def __init__(self, path: Path) -> None:
        self._conn = sqlite3.connect(path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    def _migrate(self) -> None:
        (version,) = self._conn.execute("PRAGMA user_version").fetchone()
        for index, script in enumerate(_MIGRATIONS[version:], start=version + 1):
            with self._conn:
                self._conn.executescript(script)
                self._conn.execute(f"PRAGMA user_version = {index}")

    def add(self, listing: RawListing) -> AddResult:
        """Record a listing announced by an alert.

        Returns ALREADY_SEEN for a URL already stored, DUPLICATE when the same
        flat was stored from another site, NEW otherwise.
        """
        url_key = normalize_url(str(listing.url))
        existing = self._conn.execute(
            "SELECT id FROM listings WHERE url_key = ?", (url_key,)
        ).fetchone()
        if existing is not None:
            return AddResult(AddOutcome.ALREADY_SEEN, existing["id"])

        original_id = self._find_duplicate(listing)
        status = ListingStatus.NEW if original_id is None else ListingStatus.DUPLICATE
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO listings (
                    url_key, site, url, title, rent_cc, surface_m2, city, city_key,
                    received_at, received_ts, status, duplicate_of
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    url_key,
                    listing.site.value,
                    str(listing.url),
                    listing.title,
                    listing.rent_cc,
                    listing.surface_m2,
                    listing.city,
                    city_key(listing.city) if listing.city else None,
                    listing.received_at.isoformat(),
                    listing.received_at.timestamp(),
                    status.value,
                    original_id,
                ),
            )
        listing_id = cursor.lastrowid
        if listing_id is None:
            raise sqlite3.DatabaseError("insert returned no row id")
        if original_id is None:
            return AddResult(AddOutcome.NEW, listing_id)
        return AddResult(AddOutcome.DUPLICATE, listing_id, original_id)

    def _find_duplicate(self, listing: RawListing) -> int | None:
        if listing.rent_cc is None or listing.surface_m2 is None or not listing.city:
            return None
        received = listing.received_at.timestamp()
        window = DUPLICATE_WINDOW.total_seconds()
        # Same-site matches count only when one side is an unresolved tracking
        # link: the same ad then reached us under two different URLs.
        new_is_tracker = listing.url.host in TRACKER_HOSTS
        stored_is_tracker = " OR ".join("url_key LIKE ?" for _ in TRACKER_HOSTS)
        row = self._conn.execute(
            f"""
            SELECT id FROM listings
            WHERE (site != ? OR ? OR {stored_is_tracker})
              AND city_key = ?
              AND rent_cc BETWEEN ? AND ?
              AND surface_m2 BETWEEN ? AND ?
              AND received_ts BETWEEN ? AND ?
              AND status != ?
            ORDER BY id
            LIMIT 1
            """,
            (
                listing.site.value,
                new_is_tracker,
                *(f"https://{host}/%" for host in sorted(TRACKER_HOSTS)),
                city_key(listing.city),
                listing.rent_cc - DUPLICATE_RENT_TOLERANCE_EUR,
                listing.rent_cc + DUPLICATE_RENT_TOLERANCE_EUR,
                listing.surface_m2 - DUPLICATE_SURFACE_TOLERANCE_M2,
                listing.surface_m2 + DUPLICATE_SURFACE_TOLERANCE_M2,
                received - window,
                received + window,
                ListingStatus.DUPLICATE.value,
            ),
        ).fetchone()
        return None if row is None else row["id"]

    def get(self, listing_id: int) -> StoredListing:
        row = self._conn.execute(
            "SELECT * FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()
        if row is None:
            raise ListingNotFoundError(listing_id)
        return StoredListing(
            id=row["id"],
            listing=RawListing(
                site=row["site"],
                url=row["url"],
                title=row["title"],
                rent_cc=row["rent_cc"],
                surface_m2=row["surface_m2"],
                city=row["city"],
                received_at=datetime.fromisoformat(row["received_at"]),
            ),
            status=ListingStatus(row["status"]),
            duplicate_of=row["duplicate_of"],
        )

    def set_status(self, listing_id: int, status: ListingStatus) -> None:
        """Move a listing to `status`.

        Raises:
            ListingNotFoundError: unknown id.
            InvalidTransitionError: the change is not allowed from the current status.
        """
        current = self.get(listing_id).status
        if status not in _ALLOWED_TRANSITIONS.get(current, frozenset()):
            raise InvalidTransitionError(f"{current} -> {status}")
        with self._conn:
            self._conn.execute(
                "UPDATE listings SET status = ? WHERE id = ?",
                (status.value, listing_id),
            )

    def count(self) -> int:
        (total,) = self._conn.execute("SELECT COUNT(*) FROM listings").fetchone()
        return total

    def mailbox_cursor(self) -> MailboxCursor | None:
        """Where the last mailbox read stopped, `None` before the first one."""
        row = self._conn.execute(
            "SELECT uidvalidity, last_uid FROM mailbox_state WHERE id = 1"
        ).fetchone()
        return None if row is None else MailboxCursor(row[0], row[1])

    def save_mailbox_cursor(self, cursor: MailboxCursor) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO mailbox_state (id, uidvalidity, last_uid) VALUES (1, ?, ?)
                ON CONFLICT (id) DO UPDATE
                SET uidvalidity = excluded.uidvalidity, last_uid = excluded.last_uid
                """,
                (cursor.uidvalidity, cursor.last_uid),
            )

    def cached_commute(self, cell: tuple[int, int], leg: str) -> float | None:
        row = self._conn.execute(
            "SELECT minutes FROM commute_cache "
            "WHERE cell_lat = ? AND cell_lon = ? AND leg = ?",
            (cell[0], cell[1], leg),
        ).fetchone()
        return None if row is None else row[0]

    def save_commute(self, cell: tuple[int, int], leg: str, minutes: float) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO commute_cache "
                "(cell_lat, cell_lon, leg, minutes, computed_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (cell[0], cell[1], leg, minutes, datetime.now(UTC).isoformat()),
            )

    # --- Analyses and the send queue ---------------------------------------

    def new_unanalysed(self) -> list[StoredListing]:
        """Listings still `new` with no analysis yet, oldest first."""
        rows = self._conn.execute(
            """
            SELECT id FROM listings
            WHERE status = ? AND id NOT IN (SELECT listing_id FROM analyses)
            ORDER BY id
            """,
            (ListingStatus.NEW.value,),
        ).fetchall()
        return [self.get(row["id"]) for row in rows]

    def save_analysis(self, listing_id: int, analysis: Analysis) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO analyses
                    (listing_id, notify, score, data, analysed_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    listing_id,
                    int(analysis.notify),
                    analysis.score_total,
                    analysis.model_dump_json(),
                    datetime.now(UTC).isoformat(),
                ),
            )

    def record_failure(self, listing_id: int) -> int:
        """Count one more failed analysis; returns the attempts so far."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO analysis_failures (listing_id, attempts) VALUES (?, 1)
                ON CONFLICT (listing_id) DO UPDATE SET attempts = attempts + 1
                """,
                (listing_id,),
            )
        (attempts,) = self._conn.execute(
            "SELECT attempts FROM analysis_failures WHERE listing_id = ?",
            (listing_id,),
        ).fetchone()
        return attempts

    def pending_notifications(self) -> list[tuple[StoredListing, Analysis]]:
        """Analysed listings to send, still `new`, best score first."""
        rows = self._conn.execute(
            """
            SELECT a.listing_id, a.data FROM analyses a
            JOIN listings l ON l.id = a.listing_id
            WHERE a.notify = 1 AND l.status = ?
            ORDER BY a.score DESC, a.listing_id
            """,
            (ListingStatus.NEW.value,),
        ).fetchall()
        return [
            (self.get(row["listing_id"]), Analysis.model_validate_json(row["data"]))
            for row in rows
        ]

    # --- Daily counters and small settings --------------------------------

    def bump(self, day: date, name: str, amount: int = 1) -> None:
        if amount == 0:
            return
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO daily_counts (day, name, value) VALUES (?, ?, ?)
                ON CONFLICT (day, name) DO UPDATE SET value = value + excluded.value
                """,
                (day.isoformat(), name, amount),
            )

    def daily_counts(self, day: date) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT name, value FROM daily_counts WHERE day = ?", (day.isoformat(),)
        ).fetchall()
        return {row["name"]: row["value"] for row in rows}

    def get_meta(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)
        ).fetchone()
        return None if row is None else row["value"]

    def set_meta(self, key: str, value: str) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value)
            )

    def last_email_at(self) -> datetime | None:
        value = self.get_meta("last_email_at")
        return None if value is None else datetime.fromisoformat(value)

    def set_last_email_at(self, moment: datetime) -> None:
        self.set_meta("last_email_at", moment.isoformat())
