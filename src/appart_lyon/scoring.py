"""Hard filters and the score out of 100. Pure functions, no I/O."""

import math
import re
from dataclasses import dataclass
from enum import StrEnum

from appart_lyon.config import AppConfig, Criteria, LinearComponent, Scoring
from appart_lyon.models import (
    Commute,
    Extra,
    ListingDetails,
    ParkingStatus,
    RawListing,
    Site,
)

# Share of the DPE weight per energy class.
_DPE_FACTOR = {"A": 1.0, "B": 1.0, "C": 1.0, "D": 0.6, "E": 0.2, "F": 0.0, "G": 0.0}
# Highest floor reachable without a lift that still earns the access extra.
_MAX_FLOOR_WITHOUT_LIFT = 2
_EXTRA_ITEMS = 4  # outdoor space, easy access, quiet, bright
# A room in a shared home, told by the listing title ("Chambre en colocation...",
# "Colocation - Appartement 6 pièces"). "2 pièces 1 chambre" is a whole flat.
_SHARED_HOME = re.compile(r"\bcolocation\b|\bcoloc\b|^\s*chambre\b", re.IGNORECASE)


class RejectReason(StrEnum):
    RENT_TOO_HIGH = "rent_too_high"
    SURFACE_TOO_SMALL = "surface_too_small"
    NOT_FURNISHED = "not_furnished"
    NO_PARKING = "no_parking"
    PARKING_UNKNOWN = "parking_unknown"
    DPE_G = "dpe_g"
    SHARED_HOME = "shared_home"


class ScoreComponent(StrEnum):
    RENT = "rent"
    CAR_TO_WORK_PEAK = "car_to_work_peak"
    TRANSIT_TO_CENTRE = "transit_to_centre"
    SURFACE = "surface"
    DPE = "dpe"
    TRANSIT_TO_WORK = "transit_to_work"
    EXTRAS = "extras"


@dataclass(frozen=True, slots=True)
class Score:
    total: int
    components: dict[ScoreComponent, float]
    missing: tuple[ScoreComponent, ...]


def effective_rent(raw: RawListing, details: ListingDetails) -> int | None:
    """Rent read from the listing text wins over the alert email's figure."""
    return details.rent_cc if details.rent_cc is not None else raw.rent_cc


def effective_surface(raw: RawListing, details: ListingDetails) -> float | None:
    return details.surface_m2 if details.surface_m2 is not None else raw.surface_m2


ALERT_PARKING_EVIDENCE = "Parking d'après le filtre de l'alerte (non lu dans l'annonce)"


def with_alert_parking(
    details: ListingDetails, site: Site, criteria: Criteria
) -> ListingDetails:
    """Unknown parking counts as present for sites whose alert filters on parking.

    A text that says there is no parking always wins over the filter.
    """
    if (
        details.parking is not ParkingStatus.UNKNOWN
        or site not in criteria.parking_from_alert_filter
    ):
        return details
    return details.model_copy(
        update={
            "parking": ParkingStatus.YES,
            "parking_evidence": ALERT_PARKING_EVIDENCE,
        }
    )


def reject_reasons(
    raw: RawListing, details: ListingDetails, criteria: Criteria
) -> list[RejectReason]:
    """Every hard criterion the listing fails. Empty means it passes.

    Unknown rent, surface or furnishing do not reject: they score half points
    instead. Unknown parking does reject: parking is the owner's must-have.
    """
    reasons: list[RejectReason] = []
    rent = effective_rent(raw, details)
    if rent is not None and rent > criteria.max_rent_cc:
        reasons.append(RejectReason.RENT_TOO_HIGH)
    surface = effective_surface(raw, details)
    if surface is not None and surface < criteria.min_surface_m2:
        reasons.append(RejectReason.SURFACE_TOO_SMALL)
    if criteria.furnished_required and details.furnished is False:
        reasons.append(RejectReason.NOT_FURNISHED)
    if details.parking is ParkingStatus.NO:
        reasons.append(RejectReason.NO_PARKING)
    elif details.parking is ParkingStatus.UNKNOWN:
        reasons.append(RejectReason.PARKING_UNKNOWN)
    if details.dpe == "G":
        reasons.append(RejectReason.DPE_G)
    if _SHARED_HOME.search(raw.title):
        reasons.append(RejectReason.SHARED_HOME)
    return reasons


def _linear(value: float, component: LinearComponent) -> float:
    share = (component.worst - value) / (component.worst - component.best)
    return component.weight * min(1.0, max(0.0, share))


def _extras_share(details: ListingDetails) -> float:
    items = 0
    if details.extras & {Extra.BALCONY, Extra.TERRACE}:
        items += 1
    if details.lift is True or (
        details.floor is not None and details.floor <= _MAX_FLOOR_WITHOUT_LIFT
    ):
        items += 1
    items += Extra.QUIET in details.extras
    items += Extra.BRIGHT in details.extras
    return items / _EXTRA_ITEMS


def score_listing(
    raw: RawListing,
    details: ListingDetails,
    commute: Commute | None,
    config: AppConfig,
) -> Score:
    """Score out of 100. A component with no data scores half its weight."""
    scoring = config.scoring
    commute = commute or Commute()
    rent_component = LinearComponent(
        weight=scoring.rent_weight,
        best=config.criteria.ideal_rent_cc,
        worst=scoring.rent_zero_cc or config.criteria.max_rent_cc,
    )
    linear_inputs: dict[ScoreComponent, tuple[float | None, LinearComponent]] = {
        ScoreComponent.RENT: (effective_rent(raw, details), rent_component),
        ScoreComponent.CAR_TO_WORK_PEAK: (
            commute.car_to_work_peak_min,
            scoring.car_to_work_peak,
        ),
        ScoreComponent.TRANSIT_TO_CENTRE: (
            commute.transit_to_centre_min,
            scoring.transit_to_centre,
        ),
        ScoreComponent.SURFACE: (effective_surface(raw, details), scoring.surface),
        ScoreComponent.TRANSIT_TO_WORK: (
            commute.transit_to_work_min,
            scoring.transit_to_work,
        ),
    }

    components: dict[ScoreComponent, float] = {}
    missing: list[ScoreComponent] = []
    for name, (value, component) in linear_inputs.items():
        if value is None:
            components[name] = component.weight / 2
            missing.append(name)
        else:
            components[name] = _linear(value, component)

    if details.dpe is None:
        components[ScoreComponent.DPE] = scoring.dpe_weight / 2
        missing.append(ScoreComponent.DPE)
    else:
        components[ScoreComponent.DPE] = scoring.dpe_weight * _DPE_FACTOR[details.dpe]

    components[ScoreComponent.EXTRAS] = scoring.extras_weight * _extras_share(details)

    total = math.floor(sum(components.values()) + 0.5)
    return Score(total=total, components=components, missing=tuple(missing))


def should_notify(total: int, scoring: Scoring) -> bool:
    return total >= scoring.notify_threshold
