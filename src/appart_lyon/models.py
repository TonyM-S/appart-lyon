"""Domain models shared across the pipeline."""

from dataclasses import dataclass
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl


class Site(StrEnum):
    LEBONCOIN = "leboncoin"
    SELOGER = "seloger"
    BIENICI = "bienici"
    PAP = "pap"
    LOGICIMMO = "logicimmo"


# Click-tracking hosts used in alert emails. A listing URL on one of these could
# not be resolved to the real listing page.
TRACKER_HOSTS = frozenset({"click.by.seloger.com", "click.by.logic-immo.com"})


class ListingStatus(StrEnum):
    NEW = "new"
    DUPLICATE = "duplicate"
    FILTERED = "filtered"
    NOTIFIED = "notified"
    CONTACTED = "contacted"
    DISMISSED = "dismissed"


class ParkingStatus(StrEnum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class LocationPrecision(StrEnum):
    """How precisely a listing text locates the flat, most precise first."""

    ADDRESS = "address"
    STREET = "street"
    NEIGHBOURHOOD = "neighbourhood"


class Extra(StrEnum):
    BALCONY = "balcony"
    TERRACE = "terrace"
    QUIET = "quiet"
    BRIGHT = "bright"


class RawListing(BaseModel):
    """A listing as announced by an alert email, before any enrichment."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    site: Site
    url: HttpUrl
    title: str = Field(min_length=1)
    rent_cc: int | None = Field(default=None, ge=0)
    surface_m2: float | None = Field(default=None, gt=0)
    city: str | None = None
    received_at: AwareDatetime


class LocationHint(BaseModel):
    """Where the listing text says the flat is, as found in the text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = Field(min_length=1)
    precision: LocationPrecision


class ListingDetails(BaseModel):
    """Facts read from a listing's title and description. `None` means not found."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    parking: ParkingStatus = ParkingStatus.UNKNOWN
    parking_evidence: str | None = None
    furnished: bool | None = None
    surface_m2: float | None = Field(default=None, gt=0)
    rent_cc: int | None = Field(default=None, ge=0)
    dpe: str | None = Field(default=None, pattern=r"^[A-G]$")
    floor: int | None = Field(default=None, ge=0)
    lift: bool | None = None
    extras: frozenset[Extra] = frozenset()
    location_hint: LocationHint | None = None


class GeoPoint(BaseModel):
    """Best-known position of a listing; the flat is within `radius_m` of it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    radius_m: int = Field(gt=0)
    label: str


class Commute(BaseModel):
    """Travel times in minutes from a listing. `None` means not computed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    car_to_work_peak_min: float | None = Field(default=None, ge=0)
    car_to_work_offpeak_min: float | None = Field(default=None, ge=0)
    car_from_work_peak_min: float | None = Field(default=None, ge=0)
    transit_to_work_min: float | None = Field(default=None, ge=0)
    transit_to_centre_min: float | None = Field(default=None, ge=0)


@dataclass(frozen=True, slots=True)
class MailboxCursor:
    """Where reading the alert mailbox stopped.

    IMAP UIDs only grow within one `uidvalidity`; when the server changes it, the
    UIDs are renumbered and reading starts again from the beginning.
    """

    uidvalidity: int
    last_uid: int


class Analysis(BaseModel):
    """Outcome of analysing one listing, stored until its card is sent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    details: ListingDetails
    verified: bool
    """The listing page was read (not only the alert email)."""
    reasons: list[str] = Field(default_factory=list)
    """Why it is not sent: reject reasons, `low_score`, `gone` or `error`."""
    notify: bool = False
    score_total: int | None = None
    missing: list[str] = Field(default_factory=list)
    commute: Commute | None = None
    position: GeoPoint | None = None
    message: str | None = None
    map_path: str | None = None
    """Map image sent with the card, when one could be rendered."""
